"""The Ministries page's Leaders tabs and their definer (#2418).

Under the real web database role: ``stewardship_ministry_leader_list_v1``
(migration 0207) answers only a live Administrator session, lists every
leader address exactly as the one leaders definition does, agrees with what
each user sees once signed in (``stewardship_address_leader_scope_v1``) and
with the Users page's import table for the leaders who are not users, and
audits each read by count; the Leaders and Leaders by Ministry tabs show it,
the Catalog tab reads no leader, and an unreadable read brings itself in.
"""

import csv
import io
import json
import re
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts import ministry_leaders, ministry_views
from parishkit.stewardship.accounts.leader_import import read_leaders
from parishkit.stewardship.accounts.ministry_leaders import (
    LeaderListRefused,
    read_leader_list,
)
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.deployment import ServiceRole

from ..test_source_corpus import source
from .auth_builders import signed_in
from .automation_builders import as_staff, paired
from .leader_builders import grant_role, leader
from .test_admin_report_email_cli_postgresql import revoke
from .test_admin_test_sample_cli_postgresql import runner
from .test_background_grants_postgresql import task_login
from .test_leader_import_postgresql import (  # noqa: F401
    LISTED,
    deployment,
    leaders_source,
    live_key,
    stored,
)
from .test_source_families_postgresql import (
    publish,
    source_singletons,  # noqa: F401
)
from .user_builders import convert, post, users, web

pytestmark = pytest.mark.django_db(transaction=True)

URL = "/admin/parish/ministries/"
MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0207_ministry_leader_list.sql"
)
# Every leader address the fixture's leaders definition gives: the import
# table's (none of them a user) and the Staff user, who leads Ministry 9.
EVERY = LISTED | {"staff@example.org": ("Example 3, Leader", 903, [9])}
# The fixture's one leader Member with no valid address, who leads Food
# pantry (9): the import table only counts them; both tabs name them.
UNREACHED = [{"name": "Example 9, Leader", "member_duid": 909, "ministries": [9]}]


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
    """One row per address, users included, named as the import names them,
    and each leader Member with no usable address by name, Member DUID and
    Ministries; one audit event per read, counting both kinds of row, never
    an address or a name."""
    answer = as_web_list(live_key(deployment[1]))
    rows = answer.rows
    assert answer.no_email == UNREACHED
    assert {
        row["email"]: (row["name"], row["member_duid"], row["ministries"])
        for row in rows
    } == EVERY
    # Address order, as the definer answers.
    assert [row["email"] for row in rows] == sorted(EVERY)
    events = listed()
    assert events.count() == 1
    context = AuditContext.objects.get(event__in=events)
    assert context.context == {"outcome": "succeeded", "count": len(EVERY) + 1}
    assert (context.actor_kind, context.schema) == ("portal_user", "action")
    trace = str(list(events.values())) + str(context.context)
    assert "@" not in trace and "Leader" not in trace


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
    # The leader with no usable address: named, no address, no link.
    unreached = row(region, "Example 9, Leader")
    assert "No usable email in ParishSoft" in unreached and ">909<" in unreached
    assert "href" not in unreached and "Ministry 9" in unreached
    # The line counts those who can be imported apart from them; the
    # Users page's count says where they are named.
    assert "4 leaders aren't users yet" in region
    assert "1 leader has no usable email in ParishSoft" in region
    assert listed().count() == 1
    with web():
        users_page = deployment[1].get("/admin/users/").content.decode()
    assert (
        "1 ParishSoft Ministry leader has no email address in ParishSoft, so "
        "can't sign in and isn't listed here. The Ministries page's Leaders tab "
        "names them."
    ) in users_page.replace("&#x27;", "'")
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
    """Choir's leaders are none of them users; Ministry 9's Staff user is,
    and its leader with no usable address is named. No count column."""
    region = panel(page(deployment[1], "?tab=by-ministry"), "by-ministry")
    assert "Leaders who are users" not in region and "by_ministry_sort=" in region
    assert "by_ministry_sort=users" not in region and "sort=-users" not in region
    choir = row(region, ">Choir<")
    assert "No leader is a user" in choir and "not a user" in choir
    pantry = row(region, ">Ministry 9<")
    assert "No leader is a user" not in pantry
    assert "Example 3, Leader</a>: user, not signed in yet" in pantry
    assert "Example 9, Leader: no usable email" in pantry
    # A leader who is not a user is named without a link; their "not a
    # user" is the link to the import table.
    assert (
        'Example 0, Leader: <a href="/admin/users/#leaders-table" '
        'aria-label="Not a user: import on Users">not a user</a>'
    ) in pantry
    assert listed().count() == 1


def test_leaders_without_a_usable_email_are_named_on_both_tabs(auth_service, google):
    """Ministry 9's only leader lists no usable address: both tabs name them
    (one Leaders row for the Member, though they lead two Ministries), and
    Ministry 9 says no leader has a usable email, in Ministry requests' "No
    leader" sense; Choir's other leader has an address, so Choir does not."""
    store = auth_service.store
    convert(store)
    leaders_source(store, [leader("not an address", 9, 4)])
    browser, login = signed_in()
    assert login.status_code == 302
    region = panel(page(browser, "?tab=by-ministry"), "by-ministry")
    pantry = row(region, ">Ministry 9<")
    assert "Example 0, Leader: no usable email" in pantry
    assert "No leader with a usable email in ParishSoft" in pantry
    assert "No leader is a user" not in pantry
    choir = row(region, ">Choir<")
    assert "Example 0, Leader: no usable email" in choir
    assert "No leader with a usable email" not in choir
    assert "No leader is a user" in choir
    region = panel(page(browser, "?tab=leaders"), "leaders")
    assert "Example, Member" in region and region.count("Example 0, Leader") == 2
    unreached = row(region, "Example 0, Leader")
    assert "No usable email in ParishSoft" in unreached and ">900<" in unreached
    assert "Choir" in unreached and "Ministry 9" in unreached
    assert "1 leader has no usable email in ParishSoft" in region


def test_a_ministry_with_no_leader_says_so(auth_service, google):
    """Ministry 9 lists only a Member in a role that is not a leader role, so
    it has no leader in ParishSoft at all: "No leader in ParishSoft", never
    the no-usable-email wording; nothing is no-email."""
    store = auth_service.store
    convert(store)
    leaders_source(store, [leader("member@example.org", 9, role="Member")])
    browser, login = signed_in()
    assert login.status_code == 302
    assert as_web_list(live_key(browser)).no_email == []
    region = panel(page(browser, "?tab=by-ministry"), "by-ministry")
    pantry = row(region, ">Ministry 9<")
    assert "No leader in ParishSoft" in pantry and "usable email" not in pantry
    choir = row(region, ">Choir<")
    assert "No leader in ParishSoft" not in choir and "usable email" not in choir


def test_the_no_email_leaders_are_the_import_tables_unreachable(auth_service, google):
    """The leaders the definer names as having no usable address are the
    leader Members the Users import table counts as having none.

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
    assert as_web_list(key).no_email == [
        {"name": "Example 1, Leader", "member_duid": 901, "ministries": [9]},
        {"name": "Example 2, Leader", "member_duid": 902, "ministries": [9]},
    ]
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


EXPORT = URL + "leaders/export/"


def download(browser, tab, **values):
    """Post one tab's export row as CSV, under web; the response."""
    with web():
        return post(
            browser,
            EXPORT,
            {"tab": tab, "format": "csv", "browser_timezone": "UTC"} | values,
        )


def file_rows(response):
    """The downloaded CSV's rows, under its headings."""
    assert response.status_code == 200, response.content
    return list(csv.DictReader(io.StringIO(response.content.decode(), newline="")))


def test_the_tabs_their_downloads_and_the_command_agree(
    deployment,  # noqa: F811
    auth_service,
    monkeypatch,
):
    """The same leaders, in the same order, on the tab, in the file and from
    ``ministries leaders``; each reads the definer once, and the download adds
    its own count-only event."""
    browser = deployment[1]
    run = runner(auth_service, monkeypatch)
    _, reader, _ = paired(run.service, scope="read-only")

    def command(*argv):
        """The command's result, which must succeed."""
        code, document, _ = run("ministries", "leaders", *argv, secret=reader)
        assert code == 0, document
        return document["result"]

    drawn = panel(page(browser, "?tab=leaders"), "leaders")
    assert 'id="leaders-export"' in drawn
    assert listed().count() == 1
    rows = file_rows(download(browser, "leaders"))
    assert listed().count() == 2
    printed = command()
    assert listed().count() == 3 and printed["ministries"] is None
    names = [row["Member"] for row in rows]
    assert len(names) == len(EVERY) + 1 and "Example 9, Leader" in names
    assert [row["name"] for row in printed["leaders"]] == names
    assert sorted(names, key=drawn.index) == names
    for row, shown in zip(rows, printed["leaders"], strict=True):
        assert row["Member DUID"] == str(shown["member_duid"])
        assert row["Email"] == (shown["email"] or "No usable email in ParishSoft")
        assert row["Ministries led"] == "\n".join(shown["ministries"])
    # The applied sort, not the page's default.
    descending = file_rows(download(browser, "leaders", sort="-name"))
    assert [row["Member"] for row in descending] == names[::-1]
    coverage = file_rows(download(browser, "by-ministry"))
    printed = command("--by-ministry")
    assert printed["leaders"] is None
    assert [row["Ministry"] for row in coverage] == [
        ministry["name"] for ministry in printed["ministries"]
    ]
    choir = next(row for row in coverage if row["Ministry"] == "Choir")
    assert choir["Leaders"].endswith("\nNo leader is a user")
    events = AuditEvent.objects.filter(event_type="ministry_leaders_exported")
    counts = AuditContext.objects.filter(event__in=events).order_by("created_at")
    assert [context.context for context in counts] == [
        {"outcome": "succeeded", "count": count}
        for count in (len(rows), len(rows), len(coverage))
    ]
    trace = str(list(events.values())) + str([row.context for row in counts])
    assert "@" not in trace and "Leader" not in trace.replace("leaders", "")


def test_the_download_and_command_refusals(
    deployment,  # noqa: F811
    auth_service,
    monkeypatch,
):
    """A bad choice is 400, a read is 405 and neither reads a leader; a Staff
    session is refused by both, recording no download."""
    browser = deployment[1]
    assert download(browser, "leaders", sort="duid").status_code == 400
    assert download(browser, "catalog").status_code == 400
    assert download(browser, "leaders", format="pdf").status_code == 400
    with web():
        assert browser.get(EXPORT).status_code == 405
    assert not listed().exists()
    run = runner(auth_service, monkeypatch)
    _, reader, _ = paired(run.service, scope="read-only")
    as_staff(monkeypatch)
    code, document, _ = run("ministries", "leaders", secret=reader)
    assert code == 1 and document["error"]["code"] == "denied", document
    assert download(browser, "leaders").status_code == 403
    assert not AuditEvent.objects.filter(
        event_type="ministry_leaders_exported"
    ).exists()


@pytest.mark.parametrize(
    ("ends", "error", "exit_code", "code"),
    [
        # The final recheck: the read answered, but the session ended.
        (True, None, 5, "session_ended"),
        (True, LeaderListRefused("refused"), 5, "session_ended"),
        # Refused while Python still finds the session live: safe to retry.
        (False, LeaderListRefused("refused"), 3, "unavailable"),
        (False, DatabaseError("definer failed"), 3, "unavailable"),
    ],
)
def test_the_command_reports_a_read_it_cannot_release(
    deployment,  # noqa: F811
    auth_service,
    monkeypatch,
    ends,
    error,
    exit_code,
    code,
):
    """A session that ends while the leaders are read prints nothing, a
    refused or failed read is never shown as an empty list."""
    run = runner(auth_service, monkeypatch)
    _, reader, _ = paired(run.service, scope="read-only")
    real = ministry_leaders.read_leader_list

    def read(key):
        """The real read, after which the session ends or the error is raised."""
        answer = real(key)
        if ends:
            revoke(run.service, reader)
        if error is not None:
            raise error
        return answer

    monkeypatch.setattr(ministry_leaders, "read_leader_list", read)
    status, document, _ = run("ministries", "leaders", secret=reader)
    assert (status, document["error"]["code"]) == (exit_code, code), document
    assert not document.get("result")


def test_no_campaign_has_nothing_to_download_or_print(
    auth_service, google, monkeypatch
):
    """Without a campaign that asks about Ministries the download is refused
    in plain words and the command is ``not_available``; no leader is read."""
    convert(auth_service.store)
    publish(source())
    run = runner(auth_service, monkeypatch)
    browser, login = signed_in()
    assert login.status_code == 302
    response = download(browser, "leaders")
    assert response.status_code == 409
    assert "There is nothing to download now." in response.content.decode()
    _, reader, _ = paired(run.service, scope="read-only")
    code, document, _ = run("ministries", "leaders", secret=reader)
    assert code == 1 and document["error"]["code"] == "not_available"
    assert not listed().exists()
