"""The Ministries page's Leaders tabs, without a database (#2418).

``ministry_leaders`` joins the definer's leader rows to the users the page
reads and turns them around per Ministry; ``ministry_views`` draws only the
chosen tab. The definer itself, and the page under the real web role, are
pinned in ``database/test_ministry_leader_list_postgresql.py``.
"""

import csv
import io
import re
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import RequestFactory
from openpyxl import load_workbook

from parishkit.stewardship import admin_cli, admin_ministry_leaders
from parishkit.stewardship.accounts import (
    admin_navigation,
    ministry_leader_exports,
    ministry_leaders,
    ministry_views,
)
from parishkit.stewardship.accounts.policy import Capability, Principal, allows
from parishkit.stewardship.accounts.role_refusal import role_denied
from parishkit.stewardship.admin_parity import LEDGER
from parishkit.stewardship.web import part_status as part_status_module
from parishkit.stewardship.web.tables import paginate

SIGNED_IN = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
NAMES = {4: "Choir", 7: "Ushers", 8: "Lectors", 9: "Food pantry", 12: "altar servers"}


def user(email, role, name, last_login=None):
    """One ``user_reads.user_list`` row."""
    return {
        "id": str(uuid4()),
        "email": email,
        "name": name,
        "role": role,
        "last_login": last_login,
        "identities": [],
    }


def leader(email, name, duid, ministries):
    """One definer row."""
    return {"email": email, "name": name, "member_duid": duid, "ministries": ministries}


LISTED = [
    leader("ann@example.org", "Garcia, Ana", 900, [4, 9, 12]),
    leader("bo@example.org", "Brown, Bo", 901, [4]),
    leader("staff@example.org", "Staff, Sam", 902, [9]),
]
USERS = [
    user("admin@example.org", "administrator", "Admin"),
    user("bo@example.org", "ministry_leader", "Bo B.", SIGNED_IN),
    user("staff@example.org", "staff", "Sam"),
    # A Ministry leader user who leads nothing in ParishSoft.
    user("idle@example.org", "ministry_leader", "Idle Ida"),
]


def identity(email, last_login=None, disabled=False):
    """One ``user_reads.policy_identities`` row."""
    return {
        "id": uuid4(),
        "email": email,
        "hosted_domain": None,
        "disabled": disabled,
        "last_login": last_login,
    }


IDENTITIES = [identity("bo@example.org", SIGNED_IN), identity("staff@example.org")]
# A leader Member with no usable email (``LeaderList.no_email``): she leads
# Choir, beside Bo and Ana, and Lectors (8) alone.
NO_EMAIL = [{"name": "White, Grace", "member_duid": 905, "ministries": [4, 8]}]


@pytest.fixture(autouse=True)
def names(monkeypatch):
    """Ministry names without the snapshot tables."""
    monkeypatch.setattr(
        ministry_leaders,
        "ministry_names",
        lambda duids: {duid: NAMES[duid] for duid in duids},
    )


def by_email(rows):
    """Rows keyed by address."""
    return {row["email"]: row for row in rows}


def test_each_leader_is_matched_to_their_user():
    """A user shows their role, sign-in and Edit page; a leader who is not a
    user links to the import table; a Ministry leader user who leads nothing
    is listed with no Ministries; an Administrator who leads nothing is not."""
    rows = by_email(ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES))
    assert set(rows) == {
        "ann@example.org",
        "bo@example.org",
        "staff@example.org",
        "idle@example.org",
    }
    ann = rows["ann@example.org"]
    assert (ann["user"], ann["role"], str(ann["role_label"])) == (
        False,
        None,
        "Not a user",
    )
    assert ann["url"] == "/admin/users/#leaders-table"
    assert str(ann["status"]) == "not a user"
    # Every Ministry by name, alphabetically, accents and case folded.
    assert ann["ministry_names"] == ["altar servers", "Choir", "Food pantry"]
    bo = rows["bo@example.org"]
    # The Member's name, as the import table words it, even for a user.
    assert (bo["name"], str(bo["role_label"]), bo["last_login"]) == (
        "Brown, Bo",
        "Ministry leader",
        SIGNED_IN,
    )
    assert bo["url"].startswith("/admin/users/") and bo["url"].endswith("/edit/")
    assert str(bo["status"]) == "user, signed in"
    assert str(rows["staff@example.org"]["status"]) == "user, not signed in yet"
    idle = rows["idle@example.org"]
    assert (idle["name"], idle["member_duid"], idle["ministry_names"]) == (
        "Idle Ida",
        None,
        [],
    )


def test_signed_in_needs_an_identity_that_can_still_sign_in():
    """As Ministry requests' Leaders column counts it (#1594): a user whose
    only sign-in is by a disabled identity is not signed in yet, though Last
    successful sign-in still shows it, as the Users table does; one enabled
    identity that signed in is enough."""
    users = [user("bo@example.org", "ministry_leader", "Bo B.", SIGNED_IN)]

    def status(*identities):
        """Bo's status with these identities."""
        (row,) = ministry_leaders.leader_rows(LISTED[1:2], users, identities)
        return str(row["status"]), row["last_login"]

    disabled = identity("bo@example.org", SIGNED_IN, disabled=True)
    assert status(disabled) == ("user, not signed in yet", SIGNED_IN)
    assert status(disabled, identity("bo@example.org")) == (
        "user, not signed in yet",
        SIGNED_IN,
    )
    assert status(disabled, identity("bo@example.org", SIGNED_IN))[0] == (
        "user, signed in"
    )


def test_each_ministry_lists_its_leaders_and_marks_one_without_a_user():
    """One Ministry with several leaders, in name order; one with no user;
    one with no leader at all, which is neither marked."""
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES)
    ministries = [
        {"duid": 4, "name": "Choir"},
        {"duid": 12, "name": "altar servers"},
        {"duid": 7, "name": "Ushers"},
    ]
    rows = {
        row["name"]: row for row in ministry_leaders.ministry_rows(ministries, leaders)
    }
    assert [row["name"] for row in rows["Choir"]["leaders"]] == [
        "Brown, Bo",
        "Garcia, Ana",
    ]
    assert "users" not in rows["Choir"]
    flags = {
        name: (len(row["leaders"]), row["no_user"], row["no_email"])
        for name, row in rows.items()
    }
    assert flags == {
        "Choir": (2, False, False),
        "altar servers": (1, True, False),
        "Ushers": (0, False, False),
    }


def test_the_tables_sort_on_the_server():
    """Name by default; User puts Administrator first and Not a user last;
    sign-in newest first; a raw field is refused."""
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES)

    def emails(token):
        """Addresses in the order one sort token shows them."""
        table = paginate(
            leaders,
            {"leaders_sort": token},
            prefix="leaders_",
            sorting=ministry_leaders.LEADER_SORTING,
        )
        return [row["email"] for row in table.rows]

    assert emails("name") == [
        "bo@example.org",
        "ann@example.org",
        "idle@example.org",
        "staff@example.org",
    ]
    assert emails("user")[0] == "staff@example.org"
    assert emails("user")[-1] == "ann@example.org"
    assert emails("last_login")[0] == "bo@example.org"
    with pytest.raises(ValueError):
        paginate(
            leaders,
            {"leaders_sort": "role"},
            prefix="leaders_",
            sorting=ministry_leaders.LEADER_SORTING,
        )
    rows = ministry_leaders.ministry_rows(
        [{"duid": 4, "name": "Choir"}, {"duid": 9, "name": "Food pantry"}], leaders
    )
    table = paginate(
        rows,
        {"by_ministry_sort": "-name"},
        prefix="by_ministry_",
        sorting=ministry_leaders.MINISTRY_SORTING,
    )
    assert [row["name"] for row in table.rows] == ["Food pantry", "Choir"]
    # The removed Leaders who are users count no longer sorts.
    for token in ("users", "-users"):
        with pytest.raises(ValueError):
            paginate(
                rows,
                {"by_ministry_sort": token},
                prefix="by_ministry_",
                sorting=ministry_leaders.MINISTRY_SORTING,
            )


def test_rows_without_a_sign_in_sort_last_never_before_not_a_user():
    """Last successful sign-in lists the signed-in users by time, then the
    users who never signed in ("Never"), then the leaders who are not users
    (empty), in either direction, each group in name order (the Admin
    tables' missing-values rule, ui-conventions spec "Admin tables")."""
    listed = LISTED + [leader("cy@example.org", "Adams, Cy", 903, [4])]
    users = USERS + [user("old@example.org", "ministry_leader", "Old", SIGNED_IN)]
    users[-1]["last_login"] = datetime(2026, 1, 1, tzinfo=UTC)
    leaders = ministry_leaders.leader_rows(listed, users, IDENTITIES)

    def emails(token):
        """Addresses in the order one sort token shows them."""
        table = paginate(
            leaders,
            {"leaders_sort": token},
            prefix="leaders_",
            sorting=ministry_leaders.LEADER_SORTING,
        )
        return [row["email"] for row in table.rows]

    never = ["idle@example.org", "staff@example.org"]
    not_users = ["cy@example.org", "ann@example.org"]
    assert emails("-last_login") == [
        "bo@example.org",
        "old@example.org",
        *never,
        *not_users,
    ]
    assert emails("last_login") == [
        "old@example.org",
        "bo@example.org",
        *never,
        *not_users,
    ]
    # Every other column keeps the one missing-values group.
    assert emails("member_duid")[-2:] == ["idle@example.org", "old@example.org"]


class Refusal(Exception):
    """A psycopg error stand-in carrying a SQLSTATE and its message."""

    def __init__(self, message):
        super().__init__(message)
        self.sqlstate = "42501"
        self.diag = SimpleNamespace(message_primary=message)


class Cursor:
    """A cursor whose statement fails with ``cause``, or answers ``value``."""

    def __init__(self, cause=None, value='{"leaders": []}'):
        self.cause, self.value = cause, value

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, parameters):
        """Fail as the definer would, wrapped as Django wraps it."""
        if self.cause is not None:
            error = DatabaseError("definer failed")
            error.__cause__ = self.cause
            raise error

    def fetchone(self):
        return (self.value,)


@pytest.fixture
def cursor(monkeypatch):
    """Install a stand-in cursor; ``set`` chooses how it answers."""
    from contextlib import nullcontext

    holder = {"cursor": Cursor()}
    monkeypatch.setattr(
        ministry_leaders,
        "connection",
        SimpleNamespace(cursor=lambda: holder["cursor"]),
    )
    monkeypatch.setattr(
        ministry_leaders, "transaction", SimpleNamespace(atomic=nullcontext)
    )
    monkeypatch.setattr(ministry_leaders, "current_correlation", lambda: uuid4())
    return holder


def test_the_read_tells_a_refused_session_from_a_failure(cursor):
    """The definer's own refusal fails closed as a PermissionError; any other
    database failure (a missing grant included) propagates as it is."""
    cursor["cursor"] = Cursor(Refusal(ministry_leaders.REFUSAL))
    with pytest.raises(ministry_leaders.LeaderListRefused):
        ministry_leaders.read_leader_list("key")
    cursor["cursor"] = Cursor(Refusal("permission denied for function"))
    with pytest.raises(DatabaseError):
        ministry_leaders.read_leader_list("key")


def test_the_read_keeps_only_addresses_a_user_could_have(cursor):
    """An address the users schema refuses is left out; a repeat is dropped."""
    cursor["cursor"] = Cursor(
        value='{"leaders": ['
        '{"email": "Ann@Example.org", "name": "Garcia, Ana", "member_duid": 1,'
        ' "ministries": [4]},'
        '{"email": "ann@example.org", "name": "Other", "member_duid": 2,'
        ' "ministries": [9]},'
        '{"email": "not an address", "name": "X", "member_duid": 3,'
        ' "ministries": [4]}]}'
    )
    assert ministry_leaders.read_leader_list("key").rows == [
        {
            "email": "ann@example.org",
            "name": "Garcia, Ana",
            "member_duid": 1,
            "ministries": [4],
        }
    ]


def test_the_read_names_the_leaders_without_a_usable_email(cursor):
    """The definer's no-email Members, then each address row the users schema
    refuses, by name, Member DUID and Ministries; a refused address of a
    Member who also has an accepted one is not a no-email leader; an answer
    without any names none."""
    cursor["cursor"] = Cursor(
        value='{"leaders": ['
        '{"email": "ann@example.org", "name": "Garcia, Ana", "member_duid": 1,'
        ' "ministries": [4]},'
        '{"email": "not an address", "name": " X, Y ", "member_duid": 3,'
        ' "ministries": [9]},'
        '{"email": "also bad", "name": "Garcia, Ana", "member_duid": 1,'
        ' "ministries": [4]}],'
        ' "no_email": [{"name": "White, Grace", "member_duid": 5,'
        ' "ministries": [4, 12]}]}'
    )
    assert ministry_leaders.read_leader_list("key").no_email == [
        {"name": "White, Grace", "member_duid": 5, "ministries": [4, 12]},
        {"name": "X, Y", "member_duid": 3, "ministries": [9]},
    ]
    cursor["cursor"] = Cursor(value='{"leaders": []}')
    assert ministry_leaders.read_leader_list("key").no_email == []


def page(context, tab="catalog"):
    """The Ministries page drawn on one tab, as the view draws it."""
    tabs = ministry_views.ministry_tabs("/admin/parish/ministries/", {"tab": tab})
    return render_to_string(
        "stewardship/ministries.html",
        context | {"tabs": tabs, "tabs_id": ministry_views.TABS_ID},
    )


def leaders_table(rows):
    """The Leaders tab's table of ``rows``, as the view pages it."""
    return paginate(
        rows,
        {},
        prefix=ministry_views.LEADERS_PREFIX,
        carry=(("tab", "leaders"),),
        sorting=ministry_leaders.LEADER_SORTING,
    )


def test_only_the_chosen_tab_is_drawn():
    """Three tabs, Catalog first; the others' panels are empty until chosen."""
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES)
    html = page({"leaders": leaders_table(leaders), "not_users": 1}, "leaders")
    for label in (">Catalog<", ">Leaders<", ">Leaders by Ministry<"):
        assert label in html
    assert 'id="ministry-tabs-panel-catalog"' in html
    assert "In current campaign" not in html
    assert "Ministry leaders and the Ministries they lead" in html
    # Its links keep the tab, and only its own table's view.
    assert "leaders_sort=-name" in html and "tab=leaders" in html


def test_the_leaders_tab_draws_each_column():
    """Member, Member DUID, Email, User, Last successful sign-in (browser-local),
    Ministries led; Not a user links to the import table; a user leading
    nothing says so; the line under the table counts who is not a user."""
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES)
    html = page({"leaders": leaders_table(leaders), "not_users": 1}, "leaders")
    region = html[html.index('id="ministry-tabs-panel-leaders"') :]
    for heading in (
        "Member",
        "Member DUID",
        "Email",
        "User",
        "Last successful sign-in",
        "Ministries led",
    ):
        assert heading in region
    assert (
        '<a href="/admin/users/#leaders-table" '
        'aria-label="Not a user: import on Users">Not a user</a>'
    ) in region
    assert "data-local-instant" in region and "Never" in region
    assert "None in ParishSoft" in region
    assert '<td class="numeric">900</td>' in region
    assert "1 leader isn" in region and "a user yet, so can" in region


def by_ministry(ministries, leaders):
    """The Leaders by Ministry tab drawn for these Ministries and leaders."""
    rows = ministry_leaders.ministry_rows(ministries, leaders)
    coverage = paginate(
        rows,
        {},
        prefix=ministry_views.BY_MINISTRY_PREFIX,
        carry=(("tab", "by-ministry"),),
        sorting=ministry_leaders.MINISTRY_SORTING,
    )
    return page({"coverage": coverage}, "by-ministry")


def cell(html, ministry):
    """The Leaders cell of one Ministry's row."""
    at = html.index(f'<th scope="row">{ministry}</th>')
    return html[at : html.index("</tr>", at)]


def test_the_by_ministry_tab_marks_a_ministry_with_no_user():
    """Each leader says whether they are a user; a Ministry with leaders but
    no user is marked, one with none says so."""
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES)
    rows = ministry_leaders.ministry_rows(
        [{"duid": 12, "name": "altar servers"}, {"duid": 7, "name": "Ushers"}],
        leaders,
    )
    coverage = paginate(
        rows,
        {},
        prefix=ministry_views.BY_MINISTRY_PREFIX,
        carry=(("tab", "by-ministry"),),
        sorting=ministry_leaders.MINISTRY_SORTING,
    )
    html = page({"coverage": coverage}, "by-ministry")
    # A leader who is not a user is named without a link; their "not a
    # user" links to the import table, named as the Leaders tab's link is.
    assert (
        'Garcia, Ana: <a href="/admin/users/#leaders-table" '
        'aria-label="Not a user: import on Users">not a user</a>'
    ) in html
    assert ">Garcia, Ana</a>" not in html
    assert "No leader is a user" in html
    assert "No leader in ParishSoft" in cell(html, "Ushers")
    assert "usable email" not in cell(html, "Ushers")


def test_leaders_without_a_usable_email_are_named_under_their_ministries():
    """A leader with no usable email is named, unlinked, with "no usable
    email", in name order among the others. A Ministry ParishSoft lists no
    leader for says "No leader in ParishSoft"; one whose leaders all lack a
    usable email names them and ends with "No leader with a usable email in
    ParishSoft" (importing would not help), never "No leader is a user"; one
    with a leader who is not a user beside them ends with "No leader is a
    user"; one with a user ends with neither."""
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES, NO_EMAIL)
    html = by_ministry(
        [
            {"duid": 4, "name": "Choir"},
            {"duid": 7, "name": "Ushers"},
            {"duid": 8, "name": "Lectors"},
        ],
        leaders,
    )
    ushers = cell(html, "Ushers")
    assert "No leader in ParishSoft" in ushers and "usable email" not in ushers
    lectors = cell(html, "Lectors")
    assert "White, Grace: no usable email<br>" in lectors
    assert "<strong>No leader with a usable email in ParishSoft</strong>" in lectors
    assert "No leader is a user" not in lectors
    assert "No leader in ParishSoft" not in lectors
    assert ">White, Grace</a>" not in html and "#leaders-table" not in lectors
    choir = cell(html, "Choir")
    assert (
        choir.index("Brown, Bo")
        < choir.index("Garcia, Ana")
        < choir.index("White, Grace: no usable email")
    )
    assert "No leader" not in choir
    # Ana (not a user) and Grace (no email) lead Ministry 12 together.
    grace = NO_EMAIL[0] | {"ministries": [12]}
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES, [grace])
    html = by_ministry([{"duid": 12, "name": "altar servers"}], leaders)
    servers = cell(html, "altar servers")
    assert "White, Grace: no usable email" in servers
    assert "<strong>No leader is a user</strong>" in servers
    assert "No leader with a usable email" not in servers


def test_a_refused_address_is_named_as_a_leader_without_a_usable_email(cursor):
    """An address the users schema refuses cannot sign in or be imported, so
    its leader is named as having no usable email on both tabs."""
    cursor["cursor"] = Cursor(
        value='{"leaders": [{"email": "not an address", "name": "Nobody, N",'
        ' "member_duid": 5, "ministries": [7]}]}'
    )
    listed = ministry_leaders.read_leader_list("key")
    assert listed.rows == []
    leaders = ministry_leaders.leader_rows(listed.rows, [], [], listed.no_email)
    html = by_ministry([{"duid": 7, "name": "Ushers"}], leaders)
    ushers = cell(html, "Ushers")
    assert "Nobody, N: no usable email" in ushers
    assert "No leader with a usable email in ParishSoft" in ushers
    html = page(
        {"leaders": leaders_table(leaders), "not_users": 0, "no_email": 1}, "leaders"
    )
    assert "No usable email in ParishSoft" in html and "Nobody, N" in html


def test_a_member_with_two_refused_addresses_is_named_once(cursor):
    """The definer lists refused addresses one row per address, so a Member
    with two of them, or with one and a no-email entry, is merged into one
    leader with their Ministries combined, and counted once."""
    cursor["cursor"] = Cursor(
        value='{"leaders": ['
        '{"email": "bad one", "name": "Nobody, N", "member_duid": 5,'
        ' "ministries": [7]},'
        '{"email": "bad two", "name": "Nobody, N", "member_duid": 5,'
        ' "ministries": [7, 8]}],'
        ' "no_email": [{"name": "Nobody, N", "member_duid": 5,'
        ' "ministries": [9]}]}'
    )
    listed = ministry_leaders.read_leader_list("key")
    (nobody,) = listed.no_email
    assert (nobody["member_duid"], sorted(nobody["ministries"])) == (5, [7, 8, 9])


def test_the_leaders_tab_names_a_leader_without_a_usable_email():
    """One row per such Member: name and Member DUID, "No usable email in
    ParishSoft" as the Email, Not a user without the import link (the import
    table cannot import them), no sign-in, and the Ministries they lead."""
    leaders = ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES, NO_EMAIL)
    (grace,) = [row for row in leaders if row["no_email"]]
    assert (grace["email"], grace["user"], grace["url"], grace["role"]) == (
        None,
        False,
        None,
        None,
    )
    assert grace["ministry_names"] == ["Choir", "Lectors"]
    assert str(grace["status"]) == "no usable email"
    assert not any(row["no_email"] for row in leaders if row is not grace)
    html = page(
        {"leaders": leaders_table(leaders), "not_users": 1, "no_email": 1}, "leaders"
    )
    region = html[html.index('id="ministry-tabs-panel-leaders"') :]
    at = region.index("White, Grace")
    row = region[region.rindex("<tr>", 0, at) : region.index("</tr>", at)]
    assert '<th scope="row"><span class="cell-ellipsis" title="White, Grace">' in row
    assert '<td class="numeric">905</td>' in row
    assert "<td>No usable email in ParishSoft</td>" in row
    assert '<td class="nowrap">Not a user</td>' in row
    assert "href" not in row
    assert "Choir,</span> <span" in row and "Lectors" in row
    # Ana, who is not a user but has an address, keeps the import link.
    assert region.count('aria-label="Not a user: import on Users"') == 1


def test_a_leader_without_a_usable_email_sorts_among_the_others():
    """By Member in name order; last by Email in either direction (no value);
    with the leaders who are not users by User and Last successful sign-in;
    and a Member with no name in ParishSoft is named by Member DUID."""
    unnamed = {"name": "", "member_duid": 906, "ministries": [4]}
    leaders = ministry_leaders.leader_rows(
        LISTED, USERS, IDENTITIES, [*NO_EMAIL, unnamed]
    )

    def names(token):
        """Member names in the order one sort token shows them."""
        table = paginate(
            leaders,
            {"leaders_sort": token},
            prefix="leaders_",
            sorting=ministry_leaders.LEADER_SORTING,
        )
        return [row["name"] for row in table.rows]

    assert names("name") == [
        "Brown, Bo",
        "Garcia, Ana",
        "Idle Ida",
        "Member 906",
        "Staff, Sam",
        "White, Grace",
    ]
    for token in ("email", "-email"):
        assert names(token)[-2:] == ["Member 906", "White, Grace"]
    assert names("user")[-3:] == ["Garcia, Ana", "Member 906", "White, Grace"]
    assert names("-last_login")[-3:] == ["Garcia, Ana", "Member 906", "White, Grace"]


def test_an_empty_leaders_table_has_no_line_under_it():
    """With no rows the line under the table is not drawn, so it never says
    every leader is a user of an empty list."""
    html = page({"leaders": leaders_table([]), "not_users": 0}, "leaders")
    assert "Nobody leads this campaign" in html
    assert "ministry-leaders-not-users" not in html
    assert "Every leader listed is a user" not in html
    leaders = [
        row
        for row in ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES)
        if row["user"]
    ]
    html = page({"leaders": leaders_table(leaders), "not_users": 0}, "leaders")
    assert "Every leader listed is a user." in html


def line(html):
    """The Leaders tab's line under the table."""
    start = html.index('<p class="help" id="ministry-leaders-not-users">')
    return html[start : html.index("</p>", start)]


def test_the_line_counts_the_leaders_with_no_usable_email_apart():
    """Leaders who can be imported, and those with no usable email who
    cannot, are counted apart; either alone; never "every leader is a user"
    while one has no usable email."""
    leaders = leaders_table(
        ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES, NO_EMAIL)
    )
    both = line(page({"leaders": leaders, "not_users": 1, "no_email": 2}, "leaders"))
    assert "1 leader isn't a user yet, so can't sign in." in both
    assert (
        "Import leaders on Users. 2 leaders have no usable email in ParishSoft, so "
        "can't sign in or be imported until one is added there."
    ) in both
    alone = line(page({"leaders": leaders, "not_users": 0, "no_email": 1}, "leaders"))
    assert alone.endswith(
        "1 leader has no usable email in ParishSoft, so can't sign in or be "
        "imported until one is added there."
    )
    assert "Import leaders" not in alone and "Every leader" not in alone


def test_no_campaign_says_why_nobody_leads():
    """Without a campaign that asks about Ministries nothing is read."""
    html = page({"no_campaign": True}, "leaders")
    assert "no current campaign that asks about Ministries" in html


def test_a_failed_read_shows_the_notice_that_brings_them_in(monkeypatch):
    """The tab's notice polls the shared status with its own tab, never a reload."""
    status = ministry_views.part_status(
        ministry_views.PARTS["by-ministry"], shown=3, retry=True
    )
    assert status["url"] == (
        "/admin/parish/ministries/leaders/status/?shown=3&retry=1&tab=by-ministry"
    )
    html = page({"leaders_status": status}, "by-ministry")
    region = html[html.index('id="ministry-tabs-panel-by-ministry"') :]
    region = region[: region.index("</div></div>")]
    assert 'id="ministry-coverage-unavailable"' in region
    assert "appear here by themselves" in region and "reload" not in region.lower()
    ready = ministry_views.part_status(
        ministry_views.PARTS["leaders"], shown=3, ready=True
    )
    assert ready["region"] == "ministry-tabs-panel-leaders"


ADMIN = Principal(uuid4(), frozenset({"administrator", "staff", "ministry_leader"}))
STAFF = Principal(uuid4(), frozenset({"staff"}))


def status(monkeypatch, actor, text="shown=1&retry=1&tab=leaders"):
    """Call the leaders tabs' status as ``actor``, recording its admission."""
    seen = []

    def admit(*args, capability=Capability.CONFIGURE, **kwargs):
        """Record the admission's options; admit ``actor`` if it may."""
        seen.append(kwargs | {"capability": capability})
        if not allows(actor, capability):
            raise role_denied(capability)
        return actor

    monkeypatch.setattr(ministry_views, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(ministry_views, "admin_principal", admit)
    monkeypatch.setattr(part_status_module, "current_generation", lambda: 1)
    monkeypatch.setattr(ministry_views, "editable_configuration", lambda service: None)
    request = RequestFactory().get("/admin/parish/ministries/leaders/status/?" + text)
    return ministry_views.ministry_leaders_status(request), seen


def test_the_status_is_read_only_for_administrators_and_names_its_tab(monkeypatch):
    """Admitted read-only (no activity), Administrators only; the re-read
    redraws the asking tab's panel; a bad or missing tab is the typed 400."""
    response, seen = status(monkeypatch, ADMIN)
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    text = response.content.decode()
    assert 'data-reread href="#ministry-tabs-panel-leaders"' in text
    assert seen == [{"read_only": True, "capability": Capability.MANAGE_USERS}]
    assert status(monkeypatch, STAFF)[0].status_code == 403
    for text in ("shown=1&retry=1", "shown=1&tab=catalog", "shown=1&tab=leaders&x=1"):
        assert status(monkeypatch, ADMIN, text)[0].status_code == 400
    # Without a retry the same generation is still pending.
    text = status(monkeypatch, ADMIN, "shown=1&tab=by-ministry")[0].content.decode()
    assert "data-live-pending" in text and "data-reread" not in text
    assert "tab=by-ministry" in text


def test_the_status_and_export_are_non_pages_covered_by_the_leaders_command():
    """No menu entry or page of their own; parity is the leaders command."""
    for route in ("ministry_leaders_status", "ministry_leaders_export"):
        assert route in admin_navigation.NON_PAGES
        assert LEDGER[route].detail == ("ministries leaders",)


ZONE = ZoneInfo("America/Chicago")
# The campaign's Ministries as the page's catalog lists them; 8 and 12 are
# in the campaign, and Ushers (7) is not.
CATALOG = [
    {"duid": duid, "name": name, "included": duid != 7} for duid, name in NAMES.items()
]


def rows_of(tab, listed=LISTED, no_email=NO_EMAIL):
    """A leaders tab's rows, in its default order, through the shared read."""
    answer = ministry_leaders.LeaderList(rows=listed, no_email=no_email)
    rows = ministry_views.tab_rows(tab, answer, CATALOG, (USERS, IDENTITIES))
    sorting = ministry_leader_exports.SORTINGS[tab]
    return sorting.sort_rows(rows, sorting.default)


def body(tab, fmt, rows):
    """One tab's rows as the file of one format."""
    return ministry_leader_exports.export_body(
        tab, rows, fmt, ZONE, parish="P", campaign="C", as_of=SIGNED_IN
    )


def csv_rows(tab, rows):
    """The CSV's rows, its heading row first."""
    return list(csv.reader(io.StringIO(body(tab, "csv", rows).decode(), newline="")))


def test_the_leaders_file_holds_the_tabs_rows_in_its_words():
    """Every column of the tab: the browser-zone sign-in, Never, the blank of
    a leader who is not a user, no usable email, and each Ministry on a line."""
    heading, *rows = csv_rows("leaders", rows_of("leaders"))
    assert heading == list(ministry_leader_exports.HEADINGS["leaders"])
    assert rows == [
        ["Brown, Bo", "901", "bo@example.org", "Ministry leader"]
        + ["2026-11-30 09:00:00-06:00", "Choir"],
        ["Garcia, Ana", "900", "ann@example.org", "Not a user"]
        + ["", "altar servers\nChoir\nFood pantry"],
        ["Idle Ida", "", "idle@example.org", "Ministry leader"]
        + ["Never", "None in ParishSoft"],
        ["Staff, Sam", "902", "staff@example.org", "Staff", "Never", "Food pantry"],
        ["White, Grace", "905", "No usable email in ParishSoft", "Not a user"]
        + ["", "Choir\nLectors"],
    ]


def test_the_by_ministry_file_holds_each_ministrys_leaders_and_note():
    """One row per Ministry, a line per leader with their status, then the
    page's note; no Ministry DUID and no count."""
    heading, *rows = csv_rows("by-ministry", rows_of("by-ministry"))
    assert heading == ["Ministry", "Leaders"]
    assert dict(rows) == {
        "altar servers": "Garcia, Ana: not a user\nNo leader is a user",
        "Choir": "Brown, Bo: user, signed in\nGarcia, Ana: not a user\n"
        "White, Grace: no usable email",
        "Food pantry": "Garcia, Ana: not a user\nStaff, Sam: user, not signed in yet",
        "Lectors": "White, Grace: no usable email\n"
        "No leader with a usable email in ParishSoft",
    }
    assert csv_rows("by-ministry", rows_of("by-ministry", [], []))[1][1] == (
        "No leader in ParishSoft"
    )


def test_the_files_say_what_the_tabs_say():
    """The fixed words of the file are the tab's own."""
    leaders = rows_of("leaders")
    drawn = page({"leaders": leaders_table(leaders), "not_users": 1}, "leaders")
    for words in ("No usable email in ParishSoft", "None in ParishSoft", "Never"):
        assert words in drawn
    for heading in ministry_leader_exports.HEADINGS["leaders"]:
        assert heading in drawn
    drawn = by_ministry(
        [row for row in CATALOG if row["included"]],
        ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES, NO_EMAIL),
    )
    for note in {str(row["note"]) for row in rows_of("by-ministry") if row["note"]}:
        assert f"<strong>{note}</strong>" in drawn


def test_a_name_that_looks_like_a_formula_stays_text():
    """A leader's and a Ministry's "=..." is neutralized in the CSV and literal
    text in the XLSX, whose sign-in is a native time and whose lines wrap."""
    risky = [leader("bo@example.org", "=HYPERLINK(1)", 901, [4, 9])]
    rows = rows_of("leaders", risky, [])
    assert csv_rows("leaders", rows)[1][0] == "'=HYPERLINK(1)"
    book = load_workbook(io.BytesIO(body("leaders", "xlsx", rows)))
    sheet = book["Ministry leaders"]
    cell = sheet["A2"]
    assert (cell.value, cell.data_type) == ("=HYPERLINK(1)", "s")
    assert sheet["E2"].value == datetime(2026, 11, 30, 9, 0)
    assert sheet["F2"].value == "Choir\nFood pantry"
    assert sheet["F2"].alignment.wrap_text
    information = {
        row[0]: row[1] for row in book["Report information"].iter_rows(values_only=True)
    }
    assert information["Display time zone"] == "America/Chicago"
    assert information["Leaders in this file"] == "2"
    ministry = {"name": "@SUM(1)", "leaders": [], "note": None}
    assert csv_rows("by-ministry", [ministry])[1] == ["'@SUM(1)", ""]
    sheet = load_workbook(io.BytesIO(body("by-ministry", "xlsx", [ministry]))).active
    assert (sheet["A2"].value, sheet["A2"].data_type) == ("@SUM(1)", "s")


def test_the_export_takes_only_its_own_choices(monkeypatch):
    """Each tab sorts by its own columns; XLSX by default; the zone is the
    browser's, or the parish's when it is missing or unknown."""
    from django.http import QueryDict

    monkeypatch.setattr(
        ministry_leader_exports.dates, "parish_zone", lambda: "America/New_York"
    )

    def choices(text):
        """The choices of one posted form."""
        return ministry_leader_exports._choices(QueryDict(text))

    assert choices("tab=leaders&sort=-last_login&browser_timezone=Asia/Tokyo") == (
        "leaders",
        "-last_login",
        "xlsx",
        ZoneInfo("Asia/Tokyo"),
    )
    assert choices("tab=by-ministry&format=csv&browser_timezone=Nowhere") == (
        "by-ministry",
        "name",
        "csv",
        ZoneInfo("America/New_York"),
    )
    for text in (
        "",
        "tab=catalog",
        "tab=leaders&format=pdf",
        "tab=by-ministry&sort=email",
        "tab=leaders&sort=duid",
        "tab=leaders&tab=leaders",
        "tab=leaders&q=x",
    ):
        with pytest.raises(ValueError):
            choices(text)


def post(monkeypatch, actor, *, campaign=None, rows=(), fresh="same", error=None):
    """Post the export as ``actor`` with the page's reads replaced.

    ``fresh`` is the principal the recheck finds (``actor`` by default) and
    ``error`` what reading the leaders raises instead of answering.
    """
    from contextlib import nullcontext

    recorded = []

    def admit(*args, capability=Capability.CONFIGURE, **kwargs):
        """Admit ``actor`` if it may."""
        if not allows(actor, capability):
            raise role_denied(capability)
        return actor

    exports = ministry_leader_exports
    parish = SimpleNamespace(name="P")
    configuration = SimpleNamespace(active_configuration=SimpleNamespace(parish=parish))
    monkeypatch.setattr(exports, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(exports, "admin_principal", admit)
    monkeypatch.setattr(exports, "read_transaction", nullcontext)
    monkeypatch.setattr(exports, "transaction", SimpleNamespace(atomic=nullcontext))
    monkeypatch.setattr(
        ministry_views, "_state", lambda service: (configuration, None, [], campaign)
    )
    monkeypatch.setattr(ministry_views, "page_people", lambda service: ([], []))

    def read(key):
        """The leaders, or the failure under test."""
        if error is not None:
            raise error
        return ministry_leaders.LeaderList(rows=list(rows), no_email=[])

    monkeypatch.setattr(exports, "read_leader_list", read)
    found = actor if fresh == "same" else fresh
    monkeypatch.setattr(exports, "authenticated_admin", lambda *a, **k: found)
    monkeypatch.setattr(
        exports, "record_action", lambda action, **k: recorded.append((action, k))
    )
    request = RequestFactory().post(
        "/admin/parish/ministries/leaders/export/",
        {"tab": "leaders", "format": "csv", "browser_timezone": "UTC"},
    )
    request.session = SimpleNamespace(session_key="key")
    return exports.export(request), recorded


def test_the_export_is_an_administrators_and_records_a_count(monkeypatch):
    """An Administrator gets the file and one count-only event; Staff are
    refused, and nothing to download is a plain refusal, recorded nowhere."""
    campaign = {"name": "C", "modules": ["ministry"]}
    response, recorded = post(monkeypatch, ADMIN, campaign=campaign, rows=LISTED)
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    assert re.search(
        r'filename="stewardship-ministry-leaders-\d{8}-\d{6}Z\.csv"',
        response["Content-Disposition"],
    )
    ((action, event),) = recorded
    assert action.value == "ministry_leaders_exported"
    assert event["context"] == {"outcome": "succeeded", "count": len(LISTED)}
    assert event["actor_id"] == ADMIN.identity
    response, recorded = post(monkeypatch, STAFF, campaign=campaign, rows=LISTED)
    assert response.status_code == 403 and not recorded
    for nothing in (None, {"name": "C", "modules": ["census"]}, campaign):
        response, recorded = post(monkeypatch, ADMIN, campaign=nothing)
        assert response.status_code == 409 and not recorded
        assert "There is nothing to download now." in response.content.decode()


@pytest.mark.parametrize(
    "fresh",
    [
        None,
        Principal(uuid4(), ADMIN.roles),
        Principal(ADMIN.identity, frozenset({"staff"})),
    ],
    ids=["signed out", "another user", "demoted"],
)
def test_access_lost_while_the_file_is_made_withholds_it(monkeypatch, fresh):
    """Signed out, replaced or demoted after admission: 403, no file, and the
    download recorded as failed."""
    campaign = {"name": "C", "modules": ["ministry"]}
    response, recorded = post(
        monkeypatch, ADMIN, campaign=campaign, rows=LISTED, fresh=fresh
    )
    assert response.status_code == 403 and "Content-Disposition" not in response
    assert [(event["actor_id"], event["context"]) for _, event in recorded] == [
        (ADMIN.identity, {"outcome": "failed", "count": len(LISTED)})
    ]


def test_a_file_that_cannot_be_made_is_recorded_as_failed(monkeypatch):
    """A rendering failure answers its error and records the failed download."""

    def broken(*args, **kwargs):
        """A writer that fails."""
        raise ValueError("cannot render")

    monkeypatch.setattr(ministry_leader_exports, "export_body", broken)
    campaign = {"name": "C", "modules": ["ministry"]}
    response, recorded = post(monkeypatch, ADMIN, campaign=campaign, rows=LISTED)
    assert response.status_code == 400 and "Content-Disposition" not in response
    assert [event["context"] for _, event in recorded] == [
        {"outcome": "failed", "count": len(LISTED)}
    ]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (ministry_leaders.LeaderListRefused("refused"), 403),
        (DatabaseError("definer failed"), 503),
    ],
)
def test_an_unreadable_leader_list_downloads_nothing(monkeypatch, error, status):
    """A session the definer refuses is 403, a failed read 503; no event."""
    campaign = {"name": "C", "modules": ["ministry"]}
    response, recorded = post(monkeypatch, ADMIN, campaign=campaign, error=error)
    assert response.status_code == status and not recorded
    assert "Content-Disposition" not in response


def test_each_tab_offers_its_export_only_with_rows():
    """The row posts the tab and the applied sort; no row without data."""
    leaders = leaders_table(rows_of("leaders"))
    html = page({"leaders": leaders, "not_users": 1}, "leaders")
    form = html[html.index('<form id="leaders-export"') :]
    form = form[: form.index("</form>")]
    assert 'action="/admin/parish/ministries/leaders/export/"' in form
    assert 'name="tab" value="leaders"' in form and 'name="sort" value="name"' in form
    assert "Export XLSX" in form and "Export CSV" in form and "PDF" not in form
    html = by_ministry([{"duid": 4, "name": "Choir"}], rows_of("leaders"))
    form = html[html.index('<form id="by-ministry-export"') :]
    assert 'name="tab" value="by-ministry"' in form
    for empty in (
        page({"no_campaign": True}, "leaders"),
        page({"leaders": leaders_table([])}, "leaders"),
        by_ministry([], []),
    ):
        assert "export-actions" not in empty


def test_the_command_prints_the_tabs_rows():
    """``ministries leaders``: the same rows as the files, one tab at a time,
    no Ministry DUID; a read any session may run, audited by the definer."""
    campaign = uuid4()
    document = admin_ministry_leaders.leaders_model(
        "v", campaign, rows_of("leaders"), by_ministry=False
    ).to_document()
    assert document["campaign_id"] == str(campaign) and document["ministries"] is None
    lines = csv_rows("leaders", rows_of("leaders"))[1:]
    assert [row["name"] for row in document["leaders"]] == [line[0] for line in lines]
    assert document["leaders"][0] == {
        "name": "Brown, Bo",
        "member_duid": 901,
        "email": "bo@example.org",
        "role": "ministry_leader",
        "last_login": document["leaders"][0]["last_login"],
        "status": "user, signed in",
        "ministries": ["Choir"],
    }
    assert document["leaders"][0]["last_login"].startswith("2026-11-30T15:00:00")
    document = admin_ministry_leaders.leaders_model(
        "v", campaign, rows_of("by-ministry"), by_ministry=True
    ).to_document()
    assert "@" not in str(document)
    assert document["leaders"] is None
    assert document["ministries"][0] == {
        "name": "altar servers",
        "leaders": [
            {"name": "Garcia, Ana", "status": "not a user"},
        ],
        "note": "No leader is a user",
    }
    (entry,) = [
        row for row in admin_cli.catalog() if row["name"] == "ministries leaders"
    ]
    assert entry["scope"] == "read_only" and not entry["changes_state"]
    assert entry["audit_event"] == "ministry_leaders_listed"
    assert {"--by-ministry"} <= {option["name"] for option in entry["options"]}
