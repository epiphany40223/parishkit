"""An open "cannot participate" answer stays listed (#3497, frozen 0259).

A Member's answer is the one in the Family's latest response that answers for them,
until the Family reports them moved or deceased. The first tests take answers through
the responses that leave a person out, and through a No that nobody gave, with the real
form, pages and decisions: the Limitations list, the menu's count, My review work, the
Family's page and Review one at a time must agree. The others are the migration's own.
"""

import re
from collections import Counter
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Action
from parishkit.stewardship.reports.limitation_worklist import EARLIER as EARLIER_NOTE
from parishkit.stewardship.reports.limitations import (
    LimitationsQuery,
    limitations_report,
)
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.responses.information import StaleItem
from parishkit.stewardship.responses.limitation_review import answer_id
from parishkit.stewardship.responses.models import (
    AddedMemberLink,
    LimitationReview,
    ProposedChange,
    Submission,
)

from .census_decisions import decide as decide_census
from .earlier_guards import definition_before
from .response_builders import configure
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES, definition
from .test_hub_actions_postgresql import tab
from .test_information_limitation_review_postgresql import decide_answer
from .test_ministry_exports_postgresql import leader
from .test_ministry_submit_postgresql import BOTH, Home, added, removed
from .test_report_workspace_postgresql import read as get
from .test_review_wizard_members_postgresql import position
from .test_review_wizard_postgresql import location
from .test_review_wizard_postgresql import start as start_review
from .test_review_wizard_sections_postgresql import heading, page, section
from .test_review_work_postgresql import cards, panel
from .test_stale_submit_postgresql import Device
from .test_testing_review_actions_postgresql import end_rehearsal
from .test_testing_review_streams_postgresql import menu

pytestmark = pytest.mark.django_db(transaction=True)

# Two Members who are in no Ministry.
FOUR, FIVE = "4", "5"
REPORT = "stewardship_limitations_report_v3"
GUARD = "stewardship_limitation_review_guard_v1"
GIVEN = "stewardship_limitations_given_v1"
MIGRATION = (SCHEMA_FILES / "migrations/0259_limitation_answers_kept.sql").read_text(
    encoding="utf-8"
)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", MIGRATION, re.M | re.S)[0]
EARLIER = {name: definition_before("0259", name) for name in (REPORT, GUARD)}


def says(members, proposed=None):
    """A change that answers "Cannot participate", by Member and by New Member."""

    def given(people):
        """One group of the answers."""
        return {key: {"cannot_serve": unable} for key, unable in people.items()}

    def apply(answers):
        """Give the answers as the form does."""
        answers["service"] = {
            "members": given(members),
            "proposed_members": given(proposed or {}),
        }

    return apply


@pytest.fixture
def family(response_service, google):
    """Start the case: a Family's ``Home``, with Staff signed in."""

    def begin(live=True, members=(FOUR, FIVE)):
        """The ``Home`` and Staff's browser."""
        home = Home(response_service, live=live, members=members)
        browser, *_ = leader(home.harness, google, roles=("staff",))
        return home, browser

    return begin


def item(home, response, key, kind="member"):
    """The Limitations item of one person's answer."""
    epoch = response.rehearsal_epoch_id
    return answer_id(response.family.family_duid, kind, key, epoch=epoch)


def decide(home, action, name, version, **options):
    """One decision by Staff, through the worklist's service."""
    staff = home.staff.identity
    return decide_answer(home.harness, staff, action, name, version, **options)[0]


def report_rows(home):
    """The Members' rows of the list."""
    campaign = home.harness.campaign.pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        return limitations_report(
            campaign, LimitationsQuery(), home.staff, scope=counted_now(campaign)
        )["members"]


def listed(home):
    """Each Member's listed answer: its stage, version and the response it names,
    whose time is the row's."""
    rows = report_rows(home)
    for row in rows:
        giving = Submission.objects.get(pk=row["submission_id"])
        assert row["submitted_at"] == giving.submitted_at
    return {
        row["member_key"]: (
            row["placement"].stage.value,
            row["version"],
            row["submission_id"],
        )
        for row in rows
    }


def seen(home, browser, live=True):
    """``listed``, once the menu's count and My review work's cards agree with it."""
    rows = listed(home)
    stages = Counter(stage for stage, *_ in rows.values())
    found = SimpleNamespace(harness=home.harness, admin=home.staff)
    counted = menu(found, "production" if live else "testing")["limitations_report"]
    assert counted == stages["to_review"]
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = get(browser, "/admin/")
    shown = [int(count) for *_, count, _ in cards(panel(body, "cannot_participate"))]
    assert shown == [stages["to_review"], stages["to_handle"]]
    return rows


def leave_out(home):
    """Two responses without an answer for either Member.

    ParishSoft does not list them for the first, which leaves them out. The second is
    from a page opened then and submitted after ParishSoft lists them again, so it has
    a No for each that nobody gave.
    """
    home.refresh(missing=(FOUR, FIVE))
    response = home.submit()
    assert not {FOUR, FIVE} & set(response.answers["service"]["members"])
    yield response
    device = Device.open(home.harness)
    home.refresh()
    response, _ = device.submit()
    for key in (FOUR, FIVE):
        assert response.answers["service"]["members"][key]["cannot_serve"] is False
    assert response.card_answers["not_asked"] == [FOUR, FIVE]
    yield response


@BOTH
def test_open_answers_stay_until_the_family_says_no(family, live):
    """An answer To review and one To handle stay listed and counted after each such
    response, and Staff can decide them there. A No that the Family gives takes its
    Member's off; the other then names the newer response, its decision kept."""
    home, browser = family(live)
    first = home.submit(says({FOUR: True, FIVE: True}))
    four, five = (item(home, first, key) for key in (FOUR, FIVE))
    decide(home, Action.ACCEPT, five, 0)
    name = str(first.pk)
    expected = {FOUR: ("to_review", 0, name), FIVE: ("to_handle", 1, name)}
    assert seen(home, browser, live) == expected
    for response in leave_out(home):
        assert seen(home, browser, live) == expected
        # The earlier list read the Family's current response alone.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(EARLIER[REPORT])
            cursor.execute(
                f'SELECT {REPORT}(%s,\'{{"search":"","show":"any"}}\',%s,%s)'
                "->'members'='[]'::jsonb",
                [response.campaign_id, response.mode, response.rehearsal_epoch_id],
            )
            assert cursor.fetchone() == (True,)
            transaction.set_rollback(True)
    # The guard takes no decision on a response that does not give the answer.
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="Limitation review lacks"),
        work_transaction(),
    ):
        LimitationReview.objects.create(
            actor_id=home.staff.identity,
            family_id=response.family_id,
            submission_id=response.pk,
            kind="member",
            member_key=FOUR,
            expected_version=0,
            request_key=uuid4(),
            decision="accepted",
        )
    for action, answer, version in (
        (Action.ACCEPT, four, 0),
        (Action.HANDLED, five, 1),
        (Action.BACK_TO_REVIEW, five, 2),
    ):
        made = decide(home, action, answer, version, note="Called them")
        assert made.submission_id == first.pk
    assert seen(home, browser, live) == {
        FOUR: ("to_handle", 1, name),
        FIVE: ("to_handle", 3, name),
    }
    last = home.submit(says({FOUR: False, FIVE: True}))
    assert seen(home, browser, live) == {FIVE: ("to_handle", 3, str(last.pk))}
    with pytest.raises(StaleItem):
        decide(home, Action.HANDLED, four, 1)


def drawn_row(markup, prefix, name):
    """The one row of the item ``name`` that a page draws."""
    (row,) = re.findall(rf'<tr id="{prefix}-row-{name}".*?</tr>', markup, re.S)
    return row


def test_every_page_shows_it_by_name(family):
    """Limitations, the Family's page and Review one at a time draw the answer's row
    with the Member's name and that it is from an earlier response: while the Member is
    left out and has no tab, and after the No that nobody gave."""
    home, browser = family()
    first = home.submit(says({FOUR: True}))
    name = item(home, first, FOUR)
    for _response in leave_out(home):
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            _, body = get(browser, reverse("admin:limitations_report"))
            hub = tab(browser, first.family_id, "other")
            reply = start_review(browser, stream="limitations")[0]
            run = location(reply)[1]["run"]
            markup = page(browser, run, position(run, "member", FOUR))
        for row in (
            drawn_row(body.decode(), "limitations", name),
            drawn_row(hub, "hub-other-limitations", name),
            drawn_row(section(markup), "hub-other-limitations", name),
        ):
            assert "Member 4" in row and EARLIER_NOTE in row
        assert "Member 4" in heading(markup)


def test_a_name_without_the_census_is_from_when_the_family_answered(family):
    """The response holds no names then, and ParishSoft no longer lists the Member."""
    home, _ = family(live=False, members=(FOUR,))
    configure(home.harness, census=False, selected=(4, 9, 11, 12))
    first = home.submit(says({FOUR: True}))
    assert first.answers["members"][FOUR] == {}
    home.refresh(missing=(FOUR,))
    home.submit()
    (row,) = report_rows(home)
    assert row["earlier"] and row["member_name"].startswith("Member 4 ")


def reported(**report):
    """A change that reports Member 4, which takes their Ministries off the page."""

    def apply(answers):
        """Give the report as the form does."""
        answers["members"][FOUR] = report | {"confirmed": True}
        answers["ministries"]["members"].pop(FOUR, None)

    return apply


@pytest.mark.parametrize(
    "field, live, ignored",
    [
        ("moved_household", True, True),
        ("moved_household", False, False),
        ("deceased_status", True, False),
        ("deceased_status", False, True),
    ],
)
def test_the_familys_report_ends_the_answer(family, field, live, ignored):
    """Whatever its stage, and it stays away once Staff ignored the report, as the
    Member's withdrawn Ministry requests do. Once the Family takes the report back, or
    Staff ignored it, the Family's next Yes lists it again, at the stage it had."""
    home, browser = family(live)
    first = home.submit(says({FOUR: True, FIVE: True}))
    name, five = str(first.pk), {FIVE: ("to_review", 0, str(first.pk))}
    decide(home, Action.ACCEPT, item(home, first, FOUR), 0)
    assert seen(home, browser, live) == five | {FOUR: ("to_handle", 1, name)}
    death = {"death_date": ""} if field == "deceased_status" else {}
    home.submit(reported(**{field: True}, **death), says({FIVE: True}))
    (kept,) = seen(home, browser, live)
    assert kept == FIVE
    with pytest.raises(StaleItem):
        decide(home, Action.HANDLED, item(home, first, FOUR), 1)
    if ignored:
        report = ProposedChange.objects.get(field=field)
        decide_census(home.harness, home.admin, [report], "ignore")
        assert set(seen(home, browser, live)) == {FIVE}
    form = home.open()
    (person,) = (one for one in form["members"] if one["id"] == FOUR)
    assert bool(person["request"]) is not ignored

    def lives_here(answers):
        """The Member's own answers again, as "Still lives here" gives them."""
        fields = {one["name"]: one["value"] for one in person["fields"]}
        answers["members"][FOUR] = fields
        answers["ministries"]["members"].setdefault(FOUR, {"join": [], "leave": []})

    last = home.send(form, lives_here, says({FOUR: True, FIVE: True}))
    assert seen(home, browser, live) == {
        FOUR: ("to_handle", 1, str(last.pk)),
        FIVE: ("to_review", 0, str(last.pk)),
    }


@pytest.mark.parametrize("ignored", [False, True])
def test_a_new_member_who_is_gone_takes_the_answer_along(family, ignored):
    """The Family takes the person off the form, or Staff ignored them and the Family
    submits again."""
    home, browser = family(members=())
    key = str(uuid4())
    first = home.submit(added(key), says({}, {key: True}))
    if ignored:
        home.decide_person(key, "ignore")
    assert seen(home, browser) == {key: ("to_review", 0, str(first.pk))}

    home.submit(*([] if ignored else [removed(key)]))
    assert seen(home, browser) == {}
    with pytest.raises(StaleItem):
        decide(home, Action.ACCEPT, item(home, first, key, "proposed_member"), 0)


@BOTH
def test_a_new_member_staff_entered_keeps_the_answer(family, live):
    """The form no longer shows the person, and no refresh has listed them yet. Nor is
    it lost when Staff undo the entry, before the form shows the person again."""
    home, browser = family(live, members=())
    key = str(uuid4())
    first = home.submit(added(key), says({}, {key: True}))
    home.decide_person(key, "enter")
    assert key not in home.submit().answers["proposed_members"]
    assert seen(home, browser, live) == {key: ("to_review", 0, str(first.pk))}
    decide(home, Action.ACCEPT, item(home, first, key, "proposed_member"), 0)
    expected = {key: ("to_handle", 1, str(first.pk))}
    assert seen(home, browser, live) == expected
    home.decide_person(key, "back_to_review", note="Not typed yet")
    assert seen(home, browser, live) == expected


def test_a_new_member_is_the_parishsoft_member_once_linked(family):
    """The page is open when Staff enter the person and ParishSoft lists them, so its
    response has only a No that nobody gave. The Family's next answer for the Member
    then takes the New Member's place."""
    eight, key = "8", str(uuid4())
    home, browser = family(members=(eight,))
    home.refresh(missing=(eight,))
    box = says({}, {key: True})
    first = home.submit(added(key), box)
    device = Device.open(home.harness)
    home.decide_person(key, "enter")
    home.refresh()
    link = AddedMemberLink.objects.get()
    assert (link.proposed_key, link.member_key) == (key, eight)
    box(device.answers)
    response, _ = device.submit()
    assert response.answers["proposed_members"] == {}
    assert response.card_answers["not_asked"] == [eight]
    assert seen(home, browser) == {key: ("to_review", 0, str(first.pk))}
    last = home.submit(says({eight: True}))
    assert seen(home, browser) == {eight: ("to_review", 0, str(last.pk))}
    home.submit(says({eight: False}))
    assert seen(home, browser) == {}


def test_an_ended_rehearsals_answer_does_not_count(family):
    """The new rehearsal's response leaves the Member out; the Yes is the old one's."""
    home, browser = family(live=False, members=(FOUR,))
    first = home.submit(says({FOUR: True}))
    end_rehearsal(home.harness, again=True)
    home.refresh(missing=(FOUR,))
    response = home.submit()
    assert response.rehearsal_epoch_id != first.rehearsal_epoch_id
    assert seen(home, browser, live=False) == {}


# --- The migration ----------------------------------------------------------------


def installed(cursor):
    """The three functions as installed: their whole text, owners and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=ANY(%s) ORDER BY proname",
        [[REPORT, GUARD, GIVEN]],
    )
    return cursor.fetchall()


def put_back(cursor):
    """The functions as they were before 0259."""
    cursor.execute(f"DROP FUNCTION public.{GIVEN}(uuid)")
    for statement in EARLIER.values():
        cursor.execute(statement)


# What 0259 takes out of each earlier body.
READ_HERE = {
    "SELECT r.family_duid,r.family_name,r.submitted_at,g.grp,e.key AS member_key,",
    "r.id AS submission_id,r.family_campaign_id,",
    "CASE g.grp WHEN 'members' THEN 'member' ELSE 'proposed_member' END AS kind,",
    "nullif(btrim(r.answers->g.grp->e.key->>'first_name'),''),",
    "nullif(btrim(r.answers->g.grp->e.key->>'last_name'),''))),''),",
    "CROSS JOIN LATERAL (VALUES ('members'),('proposed_members')) g(grp)",
    "CROSS JOIN LATERAL jsonb_each("
    "coalesce(r.answers->'service'->g.grp,'{}'::jsonb)) e",
    "LEFT JOIN stewardship_snapshot_member mm",
    "ON g.grp='members' AND mm.snapshot_id=x.source_id AND mm.source_key=e.key",
    "WHERE e.value->'cannot_serve'='true'::jsonb",
    "AND parameters->>'show' IN ('any','cannot_serve')",
}
CHECKED_HERE = {
    "OR response.id IS DISTINCT FROM effective",
    "OR NOT stewardship_limitation_answer_v1(response.answers,NEW.kind,NEW.member_key)",
}


@pytest.mark.parametrize("name, gone", [(REPORT, READ_HERE), (GUARD, CHECKED_HERE)])
def test_0259_takes_out_only_what_the_new_function_answers(name, gone):
    """Every other line of the newest earlier body is still there."""
    lines = [
        {line.strip() for line in text.splitlines()}
        for text in (EARLIER[name], definition(MIGRATION, name))
    ]
    assert lines[0] - lines[1] == gone


def test_0259_upgrades_to_what_a_fresh_install_has():
    """On the earlier functions, the whole file installs exactly what migrating an
    empty database installed."""
    with transaction.atomic(), connection.cursor() as cursor:
        fresh = installed(cursor)
        put_back(cursor)
        assert len(fresh) == 3 and len(installed(cursor)) == 2
        cursor.execute(MIGRATION)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


SIGNATURE = f"public.{REPORT}(uuid,jsonb,text,uuid)"
BODY, KEPT = "the Limitations list still leaves out", "a replaced function lost"
REFUSED = {
    "earlier list": (EARLIER[REPORT], BODY),
    "earlier guard": (EARLIER[GUARD], BODY),
    "no rule": (f"DROP FUNCTION public.{GIVEN}(uuid)", BODY),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", BODY),
    "jit": (f"ALTER FUNCTION {SIGNATURE} RESET jit", BODY),
    "volatile": (f"ALTER FUNCTION public.{GIVEN}(uuid) VOLATILE", BODY),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO other_3497", KEPT),
    "owner": (f"ALTER FUNCTION public.{GUARD}() OWNER TO other_3497", KEPT),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_of_0259_refuses(change):
    """The check passes as installed, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_3497")
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0259: {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
