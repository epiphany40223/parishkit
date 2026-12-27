"""The ParishSoft leaders import's pure decisions (#952 slice 6).

``plan_import`` and the row shaping decide, without I/O, which chosen
leaders become Ministry leader users and which are skipped; the views and
``pk-admin users import-leaders`` share them.
"""

import re
from uuid import uuid4

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import (
    leader_email_views,
    leader_import,
    leader_import_views,
)
from parishkit.stewardship.accounts.leader_import import (
    Leaders,
    definer_row,
    imported_ids,
    plan_import,
)
from parishkit.stewardship.accounts.user_changes import ENTRY_LIMIT
from parishkit.stewardship.jobs.leader_email_models import REQUEST_LIMIT
from parishkit.stewardship.web.refusals import UserFacingError
from parishkit.stewardship.web.tables import whole_table


def record(email, role="administrator", name="Someone"):
    """One saved user record of a ``login_rules`` list."""
    return {
        "id": f"id-{email}",
        "values": {"kind": "user", "email": email, "name": name, "role": role},
    }


def row(email, name, duid=1, ministries=(4,)):
    """One leaders-table row as ``read_leaders`` shapes it."""
    return {
        "email": email,
        "name": name,
        "member_duid": duid,
        "ministries": list(ministries),
    }


RECORDS = [record("admin@example.org"), record("staff@example.org", "staff")]
LEADERS = Leaders(
    rows=[
        row("bob@example.org", "Smith, Bob", 2),
        row("ann@example.org", "Jones, Ann", 1),
        row("staff@example.org", "Staff, Sam", 3),
    ],
    unreachable=0,
)


def test_import_all_adds_every_listed_leader_as_a_ministry_leader():
    """Each new user takes the row's Name and only the Ministry leader role."""
    plan = plan_import(RECORDS, LEADERS)
    assert [item["email"] for item in plan.added] == [
        "ann@example.org",
        "bob@example.org",
    ]
    assert [(change.email, change.after) for change in plan.changes] == [
        (
            "ann@example.org",
            {"name": "Jones, Ann", "role": "ministry_leader", "pledges": False},
        ),
        (
            "bob@example.org",
            {"name": "Smith, Bob", "role": "ministry_leader", "pledges": False},
        ),
    ]
    assert all(operation["operation"] == "add" for operation in plan.patch)
    assert imported_ids(plan.patch) == [change.id for change in plan.changes]
    # Someone listed a moment ago who is a user now is skipped, never changed.
    assert plan.skipped == [{"email": "staff@example.org", "reason": "user"}]
    assert plan.remaining == 0
    assert not any(change.grants_administrator for change in plan.changes)


def test_import_selected_skips_users_and_unlisted_addresses():
    """Only chosen leaders; a repeated choice counts once."""
    plan = plan_import(
        RECORDS,
        LEADERS,
        [
            "bob@example.org",
            "admin@example.org",
            "nobody@example.org",
            "bob@example.org",
        ],
    )
    assert [item["email"] for item in plan.added] == ["bob@example.org"]
    assert plan.skipped == [
        {"email": "admin@example.org", "reason": "user"},
        {"email": "nobody@example.org", "reason": "not_listed"},
    ]


def test_nothing_left_to_import_plans_no_change():
    """No patch at all, so the review offers no Apply."""
    plan = plan_import(RECORDS, LEADERS, ["staff@example.org"])
    assert (plan.changes, plan.patch, plan.added, plan.remaining) == ([], [], [], 0)


def test_one_change_adds_at_most_the_entry_limit():
    """More leaders than one request may add: the rest wait, counted."""
    many = Leaders(
        rows=[
            row(f"leader{number:03}@example.org", f"Leader, {number:03}", number)
            for number in range(ENTRY_LIMIT + 5)
        ],
        unreachable=0,
    )
    plan = plan_import(RECORDS, many)
    assert len(plan.patch) == ENTRY_LIMIT and plan.remaining == 5
    assert plan.added[0]["email"] == "leader000@example.org"


def test_the_email_step_follows_only_an_import_with_something_to_apply(monkeypatch):
    """#2419 ("Import, then email"): the import names its email step, the
    email review's address and this import's request key, only with a
    preview, and says why instead while no email could be sent now."""
    # One import's limit is one email Apply's, so the step covers every
    # leader one import adds.
    assert ENTRY_LIMIT == REQUEST_LIMIT
    monkeypatch.setattr(leader_import_views, "step_blocked", lambda: None)
    monkeypatch.setattr(leader_import_views, "reverse", lambda name: f"/{name}/")
    key = uuid4()
    assert leader_import_views.email_step("preview", key) == (
        {"url": "/admin:user_leader_emails/", "key": key},
        None,
    )
    assert leader_import_views.email_step(None, key) == (None, None)
    monkeypatch.setattr(leader_import_views, "step_blocked", lambda: "Paused.")
    assert leader_import_views.email_step("preview", key) == (None, "Paused.")
    assert leader_import_views.email_step(None, key) == (None, None)


@pytest.mark.parametrize("count", [1, 3])
def test_the_import_review_names_its_email_step(count):
    """The step's template: its address, the marker and key as its only
    fields (never an address), and its words in the right number; the
    first step's own place, question and done line."""
    added = LEADERS.rows[:1] * count
    key = uuid4()
    text = render_to_string(
        "stewardship/user-leader-import.html",
        {
            "added": added,
            "skipped": [],
            "preview": "signed",
            "limit": ENTRY_LIMIT,
            "confirmation": True,
            "next_step": {"url": "/admin/users/leader-emails/", "key": key},
        },
    )
    leaders = "1 leader" if count == 1 else f"{count} leaders"
    assert 'data-review-step="Step 1 of 2: Import"' in text
    assert f'data-review-done="{leaders} imported at {{time}}."' in text
    assert "Next, you can review an email telling them how to sign in." in text
    template = re.search(r"<template (.*?)>(.*?)</template>", text, flags=re.S)
    assert 'data-review-next="/admin/users/leader-emails/"' in template[1]
    assert 'data-review-next-step="Step 2 of 2: Email"' in template[1]
    assert (
        f'data-review-next-title="{leaders} imported. Email them now about how '
        'to sign in?"' in template[1]
    )
    assert 'data-review-next-working="Imported. Preparing the email…"' in template[1]
    assert (
        f'data-review-next-pending="{leaders} imported at {{time}}, not emailed '
        'yet."' in template[1]
    )
    assert (
        f'data-review-next-unknown="{leaders} imported at {{time}}; the email may '
        'have been sent. Check Last emailed."' in template[1]
    )
    assert 'data-review-next-cancel="Not now"' in template[1]
    assert 'data-review-next-again="Email them now"' in template[1]
    assert re.findall(r'name="([^"]+)" value="([^"]+)"', template[2]) == [
        ("follow_on", "import"),
        ("import", str(key)),
    ]
    # The step's fields are not the import's own: one preview only.
    assert text.count('name="preview"') == 1


def test_a_blocked_email_step_is_said_instead(monkeypatch):
    """Paused mail (or no email possible): no step, no promise, the reason."""
    text = render_to_string(
        "stewardship/user-leader-import.html",
        {
            "added": LEADERS.rows[:2],
            "skipped": [],
            "preview": "signed",
            "limit": ENTRY_LIMIT,
            "step_blocked": leader_email_views.STEP_PAUSED,
        },
    )
    assert "Nothing changes until you choose Apply. Mail is paused, so email" in text
    assert "<template" not in text and "data-review-step" not in text
    assert "Next, you can review" not in text


def test_rows_the_users_schema_refuses_are_shaped_or_dropped():
    """A bad address is dropped; a bad Name falls back to the local part."""
    assert definer_row({"email": "not an address", "name": "X"}) is None
    assert definer_row({"name": "X"}) is None
    shaped = definer_row(
        {
            "email": " Ann@Example.org ",
            "name": "",
            "member_duid": 7,
            "ministries": [4, 9],
        }
    )
    assert shaped == {
        "email": "ann@example.org",
        "name": "ann",
        "member_duid": 7,
        "ministries": [4, 9],
    }
    assert definer_row({"email": "a@example.org", "name": "x" * 201})["name"] == "a"


def test_table_rows_list_every_ministry_in_order(monkeypatch):
    """The Ministries led cell shows the whole list (#2342), sorted by name
    without regard to case; there is no short form any more."""
    names = {1: "ushers", 2: "Choir", 3: "Food pantry", 4: "Lectors", 5: "Youth"}
    monkeypatch.setattr(leader_import, "ministry_names", lambda duids: names)
    leaders = Leaders(
        rows=[{"email": "a@example.org", "ministries": [1, 2, 3, 4, 5]}], unreachable=0
    )
    (row,) = leader_import.table_rows(leaders)
    assert row["ministry_names"] == [
        "Choir",
        "Food pantry",
        "Lectors",
        "ushers",
        "Youth",
    ]
    assert "ministries_label" not in row


def test_the_table_sorts_by_name_by_default():
    """Name, Member DUID and Email sort; Name is the default."""
    sorting = leader_import.LEADER_SORTING
    assert sorting.default == "name"
    assert sorting.columns() == {"name", "member_duid", "email"}
    rows = sorting.sort_rows(LEADERS.rows, "name")
    assert [item["name"] for item in rows] == ["Jones, Ann", "Smith, Bob", "Staff, Sam"]


def choice(text):
    """``_choice`` of a posted form body."""
    return leader_import_views._choice(QueryDict(text))


def test_the_import_form_names_a_scope_and_addresses():
    """All ignores ticked rows; selected needs valid addresses; nothing else."""
    assert choice("csrfmiddlewaretoken=t&scope=all&email=a%40example.org") is None
    assert choice(
        "csrfmiddlewaretoken=t&scope=selected&email=A%40Example.org&email=b%40example.org"
    ) == ["a@example.org", "b@example.org"]
    with pytest.raises(UserFacingError, match="No leader was chosen"):
        choice("csrfmiddlewaretoken=t&scope=selected")
    for refused in (
        "csrfmiddlewaretoken=t&scope=some",
        "csrfmiddlewaretoken=t&scope=all&scope=selected",
        "csrfmiddlewaretoken=t&scope=all&name=x",
        "csrfmiddlewaretoken=t&scope=selected&email=not+an+address",
    ):
        with pytest.raises(UserFacingError, match="did not expect"):
            choice(refused)


@pytest.mark.parametrize("unheld", [None, "Chairperson or Staff"])
def test_an_empty_leaders_table_says_whether_anybody_leads(unheld):
    """Every leader is a user, or ParishSoft lists no leader at all (#3891)."""
    text = render_to_string(
        "stewardship/users-leaders.html",
        {
            "leaders": whole_table(
                [], sorting=leader_import.LEADER_SORTING, sort="name"
            ),
            "leaders_unheld": unheld,
            "import_url": "/import",
        },
    )
    hint = re.search(r'data-empty-hint="([^"]+)"', text)[1]
    if unheld is None:
        assert "every ParishSoft Ministry leader with an email address is" in hint
        assert "No ParishSoft Ministry leader is waiting for a user" in text
        assert "Nobody in ParishSoft leads" not in text
        return
    assert hint.startswith("Nothing to import: ParishSoft lists no leader for this")
    assert "is already a user" not in text and "already has one" not in text
    row = re.sub(r"<[^>]+>", "", text[text.index("<tbody>") : text.index("</tbody>")])
    assert " ".join(row.split()) == (
        "Nobody in ParishSoft leads one of this campaign's Ministries. A leader is a "
        "Member whose role in the Ministry is Chairperson or Staff. Give each leader "
        "one of these roles in ParishSoft, with a start date of today or earlier. "
        "Then choose Refresh from ParishSoft and check Leaders by Ministry."
    )
    assert "?tab=by-ministry" in text


def test_without_a_campaign_the_empty_leaders_table_says_so():
    """Neither that every leader is a user, nor to give roles in ParishSoft
    (#4054)."""
    text = render_to_string(
        "stewardship/users-leaders.html",
        {
            "leaders": whole_table(
                [], sorting=leader_import.LEADER_SORTING, sort="name"
            ),
            "leaders_unheld": None,
            "leaders_no_campaign": True,
            "import_url": "/import",
        },
    )
    assert re.search(r'data-empty-hint="([^"]+)"', text)[1] == (
        "Nothing to import yet: no current campaign asks about Ministries."
    )
    assert "Nobody leads a Ministry yet, because there is no current campaign" in text
    assert "already a user" not in text and "already has one" not in text


@pytest.mark.parametrize(
    ("rows", "unreachable", "asked"),
    [(LEADERS.rows, 0, False), ([], 2, False), ([], 0, True)],
    ids=["leaders to add", "only unreachable leaders", "nobody"],
)
@pytest.mark.parametrize("modules", [["ministry"], ["census"], None])
def test_the_page_asks_who_leads_only_with_nobody_to_list(
    monkeypatch, rows, unreachable, asked, modules
):
    """One more read, only when the leaders' own read leaves it open. Nobody can
    lead without a current campaign (``modules`` None) that asks about
    Ministries (#4054)."""
    from types import SimpleNamespace

    calls = []
    current = modules and SimpleNamespace(
        active_configuration=SimpleNamespace(values={"modules": modules})
    )
    views = leader_import_views
    monkeypatch.setattr(
        views, "read_leaders", lambda key: Leaders(rows=rows, unreachable=unreachable)
    )
    monkeypatch.setattr(views, "table_rows", lambda leaders: leaders.rows)
    monkeypatch.setattr(views, "reverse", lambda name: f"/{name}/")
    monkeypatch.setattr(
        views,
        "SystemConfiguration",
        SimpleNamespace(
            objects=SimpleNamespace(
                select_related=lambda name: SimpleNamespace(
                    first=lambda: SimpleNamespace(current_campaign=current)
                )
            )
        ),
    )
    monkeypatch.setattr(
        views,
        "roles_nobody_holds",
        lambda campaign: calls.append(campaign) or ["Chairperson", "Staff"],
    )
    request = SimpleNamespace(session=SimpleNamespace(session_key="key"))
    context = views.leaders_context(request, {}, [])
    assert calls == ([current] if asked else [])
    assert context["leaders_no_campaign"] is (asked and modules != ["ministry"])
    assert context["leaders_unheld"] == ("Chairperson or Staff" if asked else None)
