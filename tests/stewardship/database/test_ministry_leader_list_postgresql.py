"""The Ministries page's Leaders tabs and their definer (#2418).

Under the real web database role: ``stewardship_ministry_leader_list_v1``
(migration 0207) answers only a live Administrator session, lists every
leader address exactly as the one leaders definition does, agrees with what
each user sees once signed in (``stewardship_address_leader_scope_v1``) and
with the Users page's import table for the leaders who are not users, and
audits each read by count; the Leaders and Leaders by Ministry tabs show it,
the Catalog tab reads no leader, and an unreadable read brings itself in.
"""

import json
import re
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts import ministry_views
from parishkit.stewardship.accounts.leader_import import read_leaders
from parishkit.stewardship.accounts.ministry_leaders import (
    LeaderListRefused,
    read_leader_list,
)
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.deployment import ServiceRole

from .auth_builders import signed_in
from .leader_builders import grant_role, leader
from .test_background_grants_postgresql import task_login
from .test_leader_import_postgresql import (  # noqa: F401
    LISTED,
    deployment,
    leaders_source,
    live_key,
    stored,
)
from .user_builders import convert, users, web

pytestmark = pytest.mark.django_db(transaction=True)

URL = "/admin/parish/ministries/"
MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0207_ministry_leader_list.sql"
)
# Every leader address the fixture's leaders definition gives: the import
# table's (none of them a user) and the Staff user, who leads Ministry 9.
EVERY = LISTED | {"staff@example.org": ("Example 3, Leader", 903, [9])}


def listed(email="admin@example.org"):
    """The ministry-leaders-listed audit events recorded for this user."""
    return AuditEvent.objects.filter(
        event_type="ministry_leaders_listed",
        actor_id=PortalUser.objects.get(email=email).id,
    )


def as_web(key):
    """``read_leader_list``'s rows under the real web login."""
    return as_web_list(key).rows


def as_web_list(key):
    """``read_leader_list`` under the real web login, no-email Ministries too."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return read_leader_list(key)


def test_the_definer_lists_every_leader_address(deployment):  # noqa: F811
    """One row per address, users included, named as the import names them;
    one audit event per read, by count alone, never an address."""
    rows = as_web(live_key(deployment[1]))
    assert {
        row["email"]: (row["name"], row["member_duid"], row["ministries"])
        for row in rows
    } == EVERY
    # Address order, as the definer answers.
    assert [row["email"] for row in rows] == sorted(EVERY)
    events = listed()
    assert events.count() == 1
    context = AuditContext.objects.get(event__in=events)
    assert context.context == {"outcome": "succeeded", "count": len(EVERY)}
    assert (context.actor_kind, context.schema) == ("portal_user", "action")
    assert "@" not in str(list(events.values())) + str(context.context)


def test_the_definer_agrees_with_the_definition_the_scope_and_the_import(
    deployment,  # noqa: F811
):
    """The rows are the leaders definition's addresses and Ministries; a
    user's row is what that user sees once signed in; the rows that are not
    users are the import table's, names and Member DUIDs included."""
    store, browser = deployment
    key = live_key(browser)
    rows = {row["email"]: row for row in as_web(key)}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT email, array_agg(DISTINCT ministry_duid ORDER BY ministry_duid) "
            "FROM public.stewardship_ministry_leaders_v1() GROUP BY email"
        )
        defined = {email.strip(): list(duids) for email, duids in cursor.fetchall()}
    assert {email: row["ministries"] for email, row in rows.items()} == defined
    actor = PortalUser.objects.get(email="admin@example.org").id
    with connection.cursor() as cursor:
        for email in users(store):
            cursor.execute(
                "SELECT public.stewardship_address_leader_scope_v1(%s, %s)",
                [email, actor],
            )
            scope = json.loads(cursor.fetchone()[0])
            assert scope == rows.get(email, {"ministries": []})["ministries"], email
    assert rows["staff@example.org"]["ministries"] == [9]
    importable = as_web_import(key)
    assert {email: row for email, row in rows.items() if email not in users(store)} == {
        row["email"]: row for row in importable
    }


def as_web_import(key):
    """The Users page's import table rows under the real web login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return read_leaders(key).rows


def as_web_import_count(key):
    """The Users page's count of leaders with no usable email, under web."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return read_leaders(key).unreachable


def test_no_campaign_lists_nobody(auth_service, google):
    """Without a Ministry campaign there are no leaders, and that is audited."""
    convert(auth_service.store)
    browser, login = signed_in()
    assert login.status_code == 302
    assert as_web(live_key(browser)) == []
    assert listed().count() == 1


def test_the_definer_answers_only_a_live_administrator_session(deployment):  # noqa: F811
    """No key, a made-up key or the stored digest: refused, unaudited."""
    key = live_key(deployment[1])
    for refused in (None, "", "not-a-session-key", stored(key)):
        with pytest.raises(LeaderListRefused):
            as_web(refused)
    assert not AuditEvent.objects.filter(event_type="ministry_leaders_listed").exists()


def test_a_staff_session_is_refused(auth_service, google):
    """Staff see leader counts only (#1594), never this list."""
    grant_role(auth_service.store, "reader@example.org", "staff")
    convert(auth_service.store)
    google[0]["email"] = "reader@example.org"
    browser, login = signed_in()
    assert login.status_code == 302
    with pytest.raises(LeaderListRefused):
        as_web(live_key(browser))
    with web():
        assert browser.get(URL + "?tab=leaders").status_code == 403
    assert not AuditEvent.objects.filter(event_type="ministry_leaders_listed").exists()


def test_the_definer_is_installed_as_declared():
    """Migration 0207: a definer with a fixed path, web's alone to run."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.prosecdef, p.proconfig, "
            "has_function_privilege('public', p.oid, 'EXECUTE') "
            "FROM pg_proc p WHERE p.proname='stewardship_ministry_leader_list_v1'"
        )
        assert cursor.fetchall() == [
            (True, ["search_path=pg_catalog, public, pg_temp"], False)
        ]
    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="permission denied"),
    ):
        read_leader_list("no-session")


def test_the_check_block_refuses_a_wrongly_installed_definer():
    """0207's DO block passes on the real installation and raises once the
    definer is no longer one."""
    text = MIGRATION.read_text(encoding="utf-8")
    check = re.search(r"^DO \$check\$.*?^\$check\$;", text, re.M | re.S)[0]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(check)
    with (
        pytest.raises(DatabaseError, match="Migration 0207"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "ALTER FUNCTION public.stewardship_ministry_leader_list_v1(text, uuid) "
            "SECURITY INVOKER"
        )
        cursor.execute(check)


def page(browser, query=""):
    """The Ministries page as the signed-in browser sees it, under web."""
    with web():
        response = browser.get(URL + query)
    assert response.status_code == 200, response.content
    return response.content.decode()


def panel(body, key):
    """One tab's panel of the Ministries page."""
    start = body.index(f'id="ministry-tabs-panel-{key}"')
    end = body.find('<div class="tabs-panel"', start)
    return body[start : end if end > 0 else body.index("</main>", start)]


def row(region, text):
    """The table row of ``region`` that shows ``text``."""
    at = region.index(text)
    return region[region.rindex("<tr>", 0, at) : region.index("</tr>", at)]


def users_link(browser):
    """The Users page's line that leads to the Leaders tab, under web."""
    with web():
        response = browser.get("/admin/users/")
    assert response.status_code == 200, response.content
    body = response.content.decode()
    start = body.index('<p id="leaders-all-link">')
    return body[start : body.index("</p>", start)]


def test_users_links_the_leaders_tab_once_ministries_opens(deployment):  # noqa: F811
    """With ParishSoft data downloaded the menu offers Ministries, so the
    Users page's line links its Leaders tab, which opens."""
    assert f'href="{URL}?tab=leaders"' in users_link(deployment[1])
    assert page(deployment[1], "?tab=leaders")


def test_users_greys_the_leaders_tab_link_before_the_first_download(
    auth_service, google
):
    """Navigation rule 6: before the first ParishSoft download (no campaign
    either) the menu greys Ministries out and the page refuses, so the Users
    page's line is greyed out with the menu's reason and links nowhere."""
    convert(auth_service.store)
    browser, login = signed_in()
    assert login.status_code == 302
    greyed = users_link(browser)
    assert "href=" not in greyed and 'aria-disabled="true"' in greyed
    assert "ParishSoft data has not been downloaded yet" in greyed
    with web():
        assert browser.get(URL + "?tab=leaders").status_code == 409


def test_the_catalog_tab_reads_no_leader(deployment):  # noqa: F811
    """The default tab is the catalog, and only its panel is drawn."""
    body = page(deployment[1])
    assert 'aria-selected="true"' in body and "In current campaign" in body
    assert "Ministry leaders and the Ministries they lead" not in body
    assert not AuditEvent.objects.filter(event_type="ministry_leaders_listed").exists()


def test_the_leaders_tab_lists_each_leader_with_their_ministries(deployment):  # noqa: F811
    """Users by role with their Edit page; leaders who are not users link to
    the import table; one definer read per view."""
    body = page(deployment[1], "?tab=leaders")
    region = panel(body, "leaders")
    assert "Ministry leaders and the Ministries they lead" in region
    staff = row(region, "Example 3, Leader")
    assert "/admin/users/" in staff and "/edit/" in staff
    assert ">Staff<" in staff and "Ministry 9" in staff and "Never" in staff
    ann = row(region, "Example 0, Leader")
    assert 'href="/admin/users/#leaders-table" aria-label=' in ann
    assert ">900<" in ann and "Ministry 9" in ann
    assert "4 leaders aren't users yet" in region
    assert listed().count() == 1
    # Sorted on the server by any of its columns; an unknown sort is refused
    # before the leaders are read.
    sorted_body = page(deployment[1], "?tab=leaders&leaders_sort=user")
    rows = panel(sorted_body, "leaders")
    assert rows.index("Example 3, Leader") < rows.index("Example 0, Leader")
    with web():
        refused = deployment[1].get(URL + "?tab=leaders&leaders_sort=duid")
    assert refused.status_code == 400
    assert listed().count() == 2


def test_the_by_ministry_tab_marks_a_ministry_without_a_user(deployment):  # noqa: F811
    """Choir's leaders are none of them users; Ministry 9's Staff user is."""
    region = panel(page(deployment[1], "?tab=by-ministry"), "by-ministry")
    choir = row(region, ">Choir<")
    assert "No leader is a user" in choir and "not a user" in choir
    pantry = row(region, ">Ministry 9<")
    assert "No leader is a user" not in pantry
    assert "Example 3, Leader</a>: user, not signed in yet" in pantry
    # A leader who is not a user is named without a link; their "not a
    # user" is the link to the import table.
    assert (
        'Example 0, Leader: <a href="/admin/users/#leaders-table" '
        'aria-label="Not a user: import on Users">not a user</a>'
    ) in pantry
    assert listed().count() == 1


def test_a_ministry_whose_leaders_lack_a_usable_email_has_none(auth_service, google):
    """Ministry 9's only leader lists no usable address, so neither tab lists
    them and Ministry 9 has no leader, in Ministry requests' "No leader"
    sense; Choir keeps its own leader."""
    store = auth_service.store
    convert(store)
    leaders_source(store, [leader("not an address", 9)])
    browser, login = signed_in()
    assert login.status_code == 302
    region = panel(page(browser, "?tab=by-ministry"), "by-ministry")
    assert "No leader with a usable email in ParishSoft" in row(region, ">Ministry 9<")
    assert "No leader with a usable email" not in row(region, ">Choir<")
    assert "Example 0, Leader" not in region
    region = panel(page(browser, "?tab=leaders"), "leaders")
    assert "Example, Member" in region and "Example 0, Leader" not in region


def test_a_ministry_with_no_leader_says_so(auth_service, google):
    """Ministry 9 lists only a Member in a role that is not a leader role, so
    it has no leader in ParishSoft at all: "No leader in ParishSoft", never
    the no-usable-email wording; nothing is no-email."""
    store = auth_service.store
    convert(store)
    leaders_source(store, [leader("member@example.org", 9, role="Member")])
    browser, login = signed_in()
    assert login.status_code == 302
    assert as_web_list(live_key(browser)).no_email == frozenset()
    region = panel(page(browser, "?tab=by-ministry"), "by-ministry")
    pantry = row(region, ">Ministry 9<")
    assert "No leader in ParishSoft" in pantry and "usable email" not in pantry
    choir = row(region, ">Choir<")
    assert "No leader in ParishSoft" not in choir and "usable email" not in choir


def test_the_no_email_ministries_are_the_import_tables_unreachable(
    auth_service, google
):
    """The Ministries the definer names as led without a usable address are
    those of the leader Members the Users import table counts as having none.

    Two counted Members (no usable address, active, current leader role,
    in-campaign) lead Food pantry (9) alone. Every Member that must count in
    neither (inactive, ended role, non-leader role, inactive Family, and a
    Ministry outside the campaign) also has no usable address and leads Choir
    (4) or Ushers (5), which have a leader with an address or are not asked
    about: dropping the active, current-role, leader-role, Family or campaign
    filter from either read adds a Ministry or a count and fails this.
    """
    store = auth_service.store
    convert(store)
    bad = "not an address"
    leaders_source(
        store,
        [
            leader("ann@example.org", 4),
            leader(bad, 9),
            leader("also not an address", 9),
            leader(bad, 4, status="Inactive"),
            leader(bad, 4, ended=True),
            leader(bad, 4, role="Member"),
            leader(bad, 4, family="inactive"),
            leader(bad, 5),
        ],
    )
    browser, login = signed_in()
    assert login.status_code == 302
    key = live_key(browser)
    counted_ministries = {9}
    assert as_web_list(key).no_email == counted_ministries
    assert as_web_import_count(key) == 2


def test_unreadable_leaders_come_in_by_themselves(deployment, monkeypatch):  # noqa: F811
    """The tab's notice never asks for a reload; its passive status reads no
    leader, records nothing and renews no sign-in, and names the panel the
    re-read redraws."""
    from parishkit.stewardship.source.models import SourceCurrent

    def failing(_session_key):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(ministry_views, "read_leader_list", failing)
    _store, browser = deployment
    generation = SourceCurrent.objects.get().generation
    status = f"/admin/parish/ministries/leaders/status/?shown={generation}"
    region = panel(page(browser, "?tab=by-ministry"), "by-ministry")
    assert (
        f'data-live-url="{status}&amp;retry=1&amp;tab=by-ministry" data-live-pending'
    ) in region
    assert "appear here by themselves" in region
    assert "reload" not in region.lower()
    events = AuditEvent.objects.count()
    activity = PortalSession.objects.get().last_activity_at
    with web():
        ready = browser.get(status + "&retry=1&tab=by-ministry")
    assert ready.status_code == 200 and ready["Cache-Control"] == "no-store"
    follow = "#ministry-tabs-panel-by-ministry"
    assert f'<a hidden data-live-follow data-reread href="{follow}">' in (
        ready.content.decode()
    )
    assert AuditEvent.objects.count() == events
    assert PortalSession.objects.get().last_activity_at == activity
    with web():
        assert browser.get(status + "&tab=other").status_code == 400
        assert browser.get(status).status_code == 400
