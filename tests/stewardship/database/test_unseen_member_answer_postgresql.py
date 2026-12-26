"""A No that nobody gave never shares contact details (#3490, frozen 0257).

A Ministry's leaders do not see the unpublished contact details of a Member whose
current answer is "Cannot participate in any ministries" (#1591). A Submit from a
page that is out of date can store a No for a Member whose Ministries the page did
not ask about: it did not show them, or showed them as moved or deceased (#3371,
#3483). The first tests take the Family, ParishSoft and a leader through
it, with the real form, pages and file, and read the four selections themselves:
0257 changes the two that read live answers and their Testing twins alike. The
others are the migration's own.
"""

import json
import re

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.ministries import MinistryQuery
from parishkit.stewardship.responses.models import ProposedChange

from . import test_ministry_submit_postgresql as submits
from .census_decisions import decide
from .earlier_guards import definition_before
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES, definition
from .test_ministry_contacts_postgresql import (
    EMAIL,
    HIDDEN,
    contact,
    export,
    item,
    member_cell,
    worklist,
)
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import prepare as with_leaders
from .test_ministry_submit_postgresql import BOTH, Home, joins
from .test_stale_submit_postgresql import Device

pytestmark = pytest.mark.django_db(transaction=True)

# Member 4 is in Food pantry, and Staff ignored their request to join Ushers.
FOUR, PANTRY, USHERS = "4", 9, 11
ROSTERS = {FOUR: (PANTRY,)}

MIGRATION = (SCHEMA_FILES / "migrations/0257_unseen_member_answer.sql").read_text(
    encoding="utf-8"
)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", MIGRATION, re.M | re.S)[0]
# The four selections, and each as a leader of both Ministries reads it: the
# packet for a leave's contact details, the report for a join's.
ARGUMENTS = {
    "stewardship_ministry_packet_v1": "uuid,bigint[],boolean,boolean,bigint[]",
    "stewardship_ministry_packet_v2": "uuid,bigint[],boolean,boolean,bigint[],text,"
    "uuid",
    "stewardship_ministry_report_v3": "uuid,jsonb,boolean,bigint[],integer,text,"
    "integer,integer",
    "stewardship_ministry_report_v5": "uuid,jsonb,boolean,bigint[],text,uuid,"
    "integer,text,integer,integer",
}
READS = {
    "stewardship_ministry_packet_v1": "%(c)s,NULL,true,false,ARRAY[9,11]",
    "stewardship_ministry_packet_v2": "%(c)s,NULL,true,false,ARRAY[9,11],%(m)s,"
    "%(e)s::uuid",
    "stewardship_ministry_report_v3": "%(c)s,%(f)s::jsonb,false,ARRAY[9,11],11,'join'",
    "stewardship_ministry_report_v5": "%(c)s,%(f)s::jsonb,false,ARRAY[9,11],%(m)s,"
    "%(e)s::uuid,11,'join'",
}
EARLIER = {name: definition_before("0257", name) for name in ARGUMENTS}
TWINS = {name for name in ARGUMENTS if name.endswith(("_v2", "_v5"))}


def cannot(unable=True):
    """A change that answers "Cannot participate" for Member 4: Yes, which asks to
    leave Food pantry, or No, which leaves that request as it stands."""

    def apply(answers):
        """Set the box and the choices it locks together, as the form does."""
        answers["service"] = {
            "members": {FOUR: {"cannot_serve": unable}},
            "proposed_members": {},
        }
        answers["ministries"]["members"][FOUR] = {"join": [], "leave": [PANTRY]}

    return apply


@pytest.fixture
def family(response_service, google, monkeypatch):
    """Start the case: a Family whose Member 4 has a request to join Ushers that
    Staff ignored, and Food pantry's leader, signed in."""
    # Every load of ParishSoft's data lists the leaders too.
    monkeypatch.setattr(submits, "prepare", with_leaders)

    def begin(live=True):
        """The Family's ``Home`` and the leader's browser."""
        home = Home(response_service, live=live, members=(FOUR,))
        browser, *_ = leader(home.harness, google)
        home.refresh(ROSTERS)
        home.submit(joins(FOUR, USHERS))
        home.decide_request(home.request(FOUR, USHERS), "ignore")
        return home, browser

    return begin


def moved(answers):
    """A change that reports Member 4 moved, which takes their Ministries off the
    page."""
    answers["members"][FOUR] = {"moved_household": True, "confirmed": True}
    del answers["ministries"]["members"][FOUR]


def ignore_report(home):
    """Staff ignore the report, so that the form shows Member 4 as ParishSoft does."""
    reports = ProposedChange.objects.filter(field="moved_household")
    report = reports.latest("submission__family_version")
    decide(home.harness, home.admin, [report], "ignore")


def shown(home, browser, state="new"):
    """Whether the leader sees Member 4's email on the request to leave Food pantry:
    on Ministry requests, its own page and in the file, which must agree."""
    request = home.request(FOUR, PANTRY)
    assert (request.action, request.state) == ("leave", state)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        cell = member_cell(worklist(browser), request)
        page = contact(item(browser, request))
        response, file = export(browser, state="any")
    assert response.status_code == 200 and b"Member 4" in file
    found = {EMAIL in text for text in (cell, page, file.decode())}
    assert len(found) == 1
    (seen,) = found
    assert (HIDDEN in cell) is not seen
    assert ("<dt>Email</dt><dd>Not published</dd>" in page) is not seen
    return seen


def sharing(home, response):
    """The selections that give a leader of both Ministries Member 4's email. The
    two that read live answers have none of a Testing response's requests."""
    values = {
        "c": home.harness.campaign.pk,
        "f": json.dumps(MinistryQuery(history="all", state="any").selection_filters()),
        "m": response.mode,
        "e": response.rehearsal_epoch_id,
    }
    found = set()
    with connection.cursor() as cursor:
        for name, arguments in READS.items():
            cursor.execute(f"SELECT public.{name}({arguments})::text", values)
            (text,) = cursor.fetchone()
            listed = name in TWINS or response.mode == "live"
            assert ('"not_published"' in text or EMAIL in text) is listed, name
            if EMAIL in text:
                found.add(name)
    return found


@BOTH
def test_a_no_nobody_gave_keeps_the_details_withheld(family, live):
    """#3490's four steps. Then the Family answers No on a page that does show
    Member 4, which shares them again, but never on a Testing request."""
    home, browser = family(live)
    # 1. Yes, which asks to leave Food pantry.
    response = home.submit(cannot())
    assert not sharing(home, response) and not shown(home, browser)
    # 2. ParishSoft stops listing Member 4, and so does the next response.
    home.refresh(missing=(FOUR,))
    assert FOUR not in home.submit().answers["service"]["members"]
    # 3. The form is open when ParishSoft lists the Member again.
    device = Device.open(home.harness)
    assert FOUR not in device.answers["members"]
    home.refresh(ROSTERS)
    # 4. The response to that page has a No for the Member.
    response, _ = device.submit()
    assert response.answers["service"]["members"][FOUR]["cannot_serve"] is False
    assert response.card_answers == {"unseen": [FOUR], "not_asked": [FOUR]}
    assert not sharing(home, response) and not shown(home, browser)
    # The earlier selections took that No for the Member's answer.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in EARLIER.values():
            cursor.execute(statement)
        assert sharing(home, response) == (set(ARGUMENTS) if live else set())
        transaction.set_rollback(True)
    response = home.submit(cannot(False))
    assert response.card_answers is None
    assert sharing(home, response) == (set(ARGUMENTS) if live else set())
    assert shown(home, browser) is live


@pytest.mark.parametrize("devices", [1, 2])
def test_a_report_staff_ignored_keeps_the_details_withheld(family, devices):
    """Staff accept the leave that the Yes asked for, and the Family then reports
    Member 4 moved, which Staff ignore. With one device, ParishSoft does not list the
    Member when the form is opened and does when it is submitted. With two, both show
    the report, and the phone submits before the laptop. Neither page asked about the
    Member's Ministries, though the laptop's did show the Member."""
    home, browser = family()
    home.submit(cannot())
    home.decide_request(home.request(FOUR, PANTRY), "accept")
    home.submit(moved)
    if devices == 1:
        ignore_report(home)
        home.refresh(missing=(FOUR,))
        device = Device.open(home.harness)
        home.refresh(ROSTERS)
    else:
        device, phone = Device.open(home.harness), Device.open(home.harness)
        phone.submit()
        ignore_report(home)
    assert (FOUR in device.answers["members"]) is (devices == 2)
    response, _ = device.submit()
    assert response.answers["service"]["members"][FOUR]["cannot_serve"] is False
    unseen = {"unseen": [FOUR]} if devices == 1 else {}
    assert response.card_answers == unseen | {"not_asked": [FOUR]}
    assert not sharing(home, response) and not shown(home, browser, "resolved")
    # A No that the Family does give shares them again.
    response = home.submit(cannot(False))
    assert sharing(home, response) == set(ARGUMENTS)
    assert shown(home, browser, "resolved")


def test_a_response_that_leaves_the_member_out_keeps_the_yes(family):
    """ParishSoft stops listing Member 4 for a while, and the Family submits
    meanwhile: no answer, so the Yes stands."""
    home, browser = family()
    home.submit(cannot())
    home.refresh(missing=(FOUR,))
    response = home.submit()
    assert FOUR not in response.answers["service"]["members"]
    home.refresh(ROSTERS)
    assert not sharing(home, response) and not shown(home, browser)


def test_a_no_the_family_gave_shares_again(family):
    """With card answers that name nobody as not asked; the first test has a response
    without card answers."""
    home, browser = family()
    home.submit(cannot())
    device = Device.open(home.harness)
    cannot(False)(device.answers)
    cards = {"members": {}, "ministries": {}}
    response, _ = device.submit(card_answers=cards)
    assert response.card_answers == cards
    assert sharing(home, response) == set(ARGUMENTS) and shown(home, browser)


# --- The migration -------------------------------------------------------------

CONDITION = (
    "        AND (s.card_answers->'not_asked' OPERATOR(pg_catalog.?) e.key)"
    " IS NOT TRUE\n"
)
COMMENT = (
    "    -- Nor can the No stored for a person the submitted page did not ask about,\n"
    "    -- whom the response names under 'not_asked' (#3490): nobody gave it.\n"
)


def own_bodies(cursor):
    """Put 0257's own bodies back, in the caller's rolled-back transaction: 0273
    (#3947) has since replaced three of them."""
    cursor.execute("SET LOCAL check_function_bodies = false")
    for name in ARGUMENTS:
        cursor.execute(definition(MIGRATION, name))


def installed(cursor):
    """Each selection as installed: its whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=ANY(%s) ORDER BY proname",
        [list(ARGUMENTS)],
    )
    return cursor.fetchall()


@pytest.mark.parametrize("name", ARGUMENTS)
def test_only_the_condition_is_new(name):
    """Each frozen body is the newest earlier one with the condition added."""
    new = definition(MIGRATION, name)
    for added in (CONDITION, COMMENT):
        assert new.count(added) == 1
        new = new.replace(added, "")
    assert new.strip() == EARLIER[name].strip()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the earlier bodies, the whole file installs exactly what migrating an
    empty database installed."""
    with transaction.atomic(), connection.cursor() as cursor:
        own_bodies(cursor)
        fresh = installed(cursor)
        assert len(fresh) == len(ARGUMENTS)
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in EARLIER.values():
            cursor.execute(statement)
        earlier = installed(cursor)
        assert all(old != new for old, new in zip(earlier, fresh, strict=True))
        cursor.execute(MIGRATION)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


REPORT = "stewardship_ministry_report_v3"
SIGNATURE = f"public.{REPORT}({ARGUMENTS[REPORT]})"
BODY, KEPT = "a Ministry list still takes", "a replaced function lost or changed"
REFUSED = {name: (statement, BODY) for name, statement in EARLIER.items()} | {
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", BODY),
    "volatile": (f"ALTER FUNCTION {SIGNATURE} VOLATILE", BODY),
    "search path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", BODY),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO stewardship_other", BODY),
    "jit": (f"ALTER FUNCTION {SIGNATURE} RESET jit", KEPT),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO other_3490", KEPT),
    "revoke": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURE} FROM PUBLIC", KEPT),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO other_3490", KEPT),
    "second definition": (
        f"CREATE FUNCTION public.{REPORT}(uuid) RETURNS int LANGUAGE sql AS 'SELECT 1'",
        KEPT,
    ),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes as installed, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute("CREATE ROLE other_3490")
        own_bodies(cursor)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0257: {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
