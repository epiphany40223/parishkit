"""ParishSoft Ministry leaders without a user, and their import (#952 slice 6).

Under the real web database role: the leaders definer (migration 0054)
answers only a live Administrator session, agrees with 0042's leaders
definition, audits each read by count; the Users page lists the leaders
below the users table; Import selected and Import all review the chosen
leaders and Apply records one configuration change with its audit rows, through
``pk-admin get``/``post`` too (#2780).
"""

import json
import re
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts.admin_session_store import digest
from parishkit.stewardship.accounts.leader_import import LeadersRefused, read_leaders
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy_models import PolicySecurityEvent, PortalUser
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.deployment import ServiceRole

from ..policy_factory import address
from .admin_cli_helpers.generic import form, generic, out
from .auth_builders import signed_in, unguarded
from .automation_builders import paired
from .campaign_builders import add_draft, change
from .leader_builders import grant_role, leader, with_leaders
from .response_builders import response_source
from .task_logins import task_login
from .test_source_families_postgresql import publish
from .user_builders import (
    USERS,
    add_rules,
    convert,
    installed,
    post,
    token,
    user_change,
    user_id,
    users,
    web,
)

pytestmark = pytest.mark.django_db(transaction=True)

IMPORT = "/admin/users/leaders/import/"
# The Users page's Leaders to add tab (#3146).
LEADERS_TAB = USERS + "?tab=leaders"
MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0054_leaders_without_user.sql"
)
# #995's migration, which replaced the definer to compare the key's digest.
DIGESTS = MIGRATION.with_name("0057_admin_session_key_digests.sql")
# Leader Members get DUIDs from 900 and the name "Example <n>, Leader", in
# this order (leader_builders.with_leaders).
LEADERS = [
    leader("ann@example.org", 9),  # 900
    # Two Members share one address: one row, their Ministries' union, and
    # the first Member by name gives the Name and DUID.
    leader("shared@example.org", 4),  # 901
    leader(" Shared@Example.org ", 9, role="Chairperson"),  # 902
    # Already a user: never listed.
    leader("staff@example.org", 9),  # 903
    # An active Member of a parishioner Family leads, as a non-parishioner
    # (every leader above) does.
    leader("parish@example.org", 4, family="parishioner"),  # 904
    # Inactive Members, Members of an inactive Family, a role that is not a
    # leader role and a Ministry outside the campaign lead nothing.
    leader("inactive@example.org", 9, status="Inactive"),  # 905
    leader("gone@example.org", 9, family="inactive"),  # 906
    leader("member@example.org", 9, role="Member"),  # 907
    leader("outside@example.org", 5),  # 908
    # A leader with no valid address cannot sign in: only counted.
    leader("not an address", 9),  # 909
]
LISTED = {
    "ann@example.org": ("Example 0, Leader", 900, [9]),
    "shared@example.org": ("Example 1, Leader", 901, [4, 9]),
    "parish@example.org": ("Example 4, Leader", 904, [4]),
    # The response fixture's own Choir Chairperson.
    "valid@example.org": ("Example, Member", 3, [4]),
}


def leaders_source(store, leaders=LEADERS):
    """A draft campaign asking about Choir (4) and Food pantry (9), and leaders.

    Promotes the response fixture's source with the leader Members (no
    Family effects), then turns Ministry stewardship on for those two
    Ministries through the ordinary configuration path.
    """
    from parishkit.stewardship.campaigns.domain import EnabledModules
    from parishkit.stewardship.campaigns.models import Campaign
    from parishkit.stewardship.source.models import SourceCurrent, SourceMutationLease

    add_draft(store, store.active(), uuid4())
    campaign = Campaign.objects.get(
        pk=SystemConfiguration.objects.get().current_campaign_id
    )
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)
    source = response_source()
    source.ministry_types[5] = {"id": 5, "name": "Ushers"}
    source.ministry_type_memberships[5] = {"membership": []}
    publish(with_leaders(source, leaders))
    values = campaign.active_configuration.values
    result = change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(campaign.pk),
                "values": {
                    "modules": EnabledModules.from_list(
                        sorted({*values["modules"], "ministry"})
                    ).to_list(),
                    "ministry_duids": [4, 9],
                },
            }
        ],
    )
    assert result.state == "applied"


@pytest.fixture
def deployment(auth_service, google):
    """A users deployment with leaders in ParishSoft; the Administrator signed in."""
    store = auth_service.store
    add_rules(store, address("staff@example.org", ("staff",)))
    convert(store)
    leaders_source(store)
    browser, login = signed_in()
    assert login.status_code == 302
    return store, browser


def live_key(browser):
    """The Admin session key this browser's cookie carries (#995).

    The database stores only its digest (``stored``), which the definer
    refuses like any other unknown key.
    """
    return browser.cookies["pk_admin"].value


def stored(key):
    """The ``stewardship_portal_session.session_id`` of a session key."""
    return digest(key)


def listed(email="admin@example.org"):
    """The leaders-listed audit events recorded for this address's user."""
    return AuditEvent.objects.filter(
        event_type="user_leaders_listed",
        actor_id=PortalUser.objects.get(email=email).id,
    )


def as_web(key):
    """``read_leaders`` under the real web login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return read_leaders(key)


def test_the_definer_lists_leaders_without_a_user(deployment):
    """Rows, names "Last, first", the union of Ministries, the unreachable count."""
    leaders = as_web(live_key(deployment[1]))
    assert {
        row["email"]: (row["name"], row["member_duid"], row["ministries"])
        for row in leaders.rows
    } == LISTED
    # Name order, as the table's default.
    assert [row["email"] for row in leaders.rows] == list(LISTED)
    assert leaders.unreachable == 1
    # One audit event per read, by count alone; never an address.
    events = listed()
    assert events.count() == 1
    context = AuditContext.objects.get(event__in=events)
    assert context.context == {"outcome": "succeeded", "count": len(LISTED)}
    assert (context.actor_kind, context.schema) == ("portal_user", "action")
    assert "@" not in str(list(events.values())) + str(context.context)


def test_the_definer_agrees_with_the_leaders_definition(deployment):
    """Every address 0042 counts as a leader, and no other, less the users.

    0054 copies 0042's conditions to keep leaders with no valid address;
    this pins the copy to the original on the same data.
    """
    store, browser = deployment
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT email, array_agg(DISTINCT ministry_duid ORDER BY ministry_duid) "
            "FROM public.stewardship_ministry_leaders_v1() GROUP BY email"
        )
        defined = {email.strip(): list(duids) for email, duids in cursor.fetchall()}
    users_now = set(users(store))
    expected = {
        email: duids for email, duids in defined.items() if email not in users_now
    }
    assert "staff@example.org" in defined and "staff@example.org" not in expected
    rows = as_web(live_key(browser)).rows
    assert {row["email"]: row["ministries"] for row in rows} == expected


def test_no_campaign_or_source_lists_nobody(auth_service, google):
    """Without a Ministry campaign there are no leaders, and that is audited."""
    convert(auth_service.store)
    browser, login = signed_in()
    assert login.status_code == 302
    leaders = as_web(live_key(browser))
    assert (leaders.rows, leaders.unreachable) == ([], 0)
    assert listed().count() == 1


def test_the_definer_answers_only_a_live_administrator_session(deployment):
    """No key, a made-up key, the stored session_id, a revoked session, or a
    recovery since: refused."""
    from parishkit.stewardship.accounts.sessions import database_now

    key = live_key(deployment[1])
    # The stored digest names no session: the definer digests what it gets.
    for refused in (None, "", "not-a-session-key", "x" * 40, stored(key)):
        with pytest.raises(LeadersRefused):
            as_web(refused)
    assert listed().count() == 0
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO stewardship_admin_revocation "
            "(id, created_at, actor_id, correlation_id, activation_id) "
            "VALUES (%s, clock_timestamp(), NULL, %s, %s)",
            [uuid4(), uuid4(), uuid4()],
        )
    with pytest.raises(LeadersRefused):
        as_web(key)
    with unguarded():
        PortalSession.objects.filter(session_id=stored(key)).update(
            revoked_at=database_now()
        )
    with pytest.raises(LeadersRefused):
        as_web(key)
    assert listed().count() == 0


# Session times that each break one liveness rule while every CHECK still
# holds (activity never before sign-in, nor at or after the deadline).
AGED_SESSIONS = {
    # Idle past the 60-minute limit, its deadline still ahead.
    "idle": (
        "authenticated_at=least(authenticated_at,"
        " clock_timestamp()-interval '61 minutes'),"
        " last_activity_at=clock_timestamp()-interval '61 minutes'"
    ),
    # Active five minutes ago, but its absolute deadline has passed.
    "expired": (
        "authenticated_at=clock_timestamp()-interval '10 minutes',"
        " last_activity_at=clock_timestamp()-interval '5 minutes',"
        " expires_at=clock_timestamp()-interval '1 minute'"
    ),
}


@pytest.mark.parametrize("aged", sorted(AGED_SESSIONS))
def test_the_definer_refuses_an_idle_or_expired_session(deployment, aged):
    """Past the 60-minute idle limit, or past its deadline: refused, unaudited."""
    key = live_key(deployment[1])
    as_web(key)
    assert listed().count() == 1
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE stewardship_portal_session SET {AGED_SESSIONS[aged]} "
            "WHERE session_id=%s",
            [stored(key)],
        )
    with pytest.raises(LeadersRefused):
        as_web(key)
    assert listed().count() == 1


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_other_roles_get_neither_the_list_nor_the_import(auth_service, google, role):
    """The definer refuses a Staff or Ministry leader session; so do the routes."""
    grant_role(auth_service.store, "reader@example.org", role)
    convert(auth_service.store)
    google[0]["email"] = "reader@example.org"
    browser, login = signed_in()
    assert login.status_code == 302
    with pytest.raises(LeadersRefused):
        as_web(live_key(browser))
    with web():
        response = post(browser, IMPORT, {"scope": "all"})
    assert response.status_code == 403
    assert not AuditEvent.objects.filter(event_type="user_leaders_listed").exists()


def test_the_definer_is_installed_as_declared():
    """Migration 0054: a definer with a fixed path, web's alone to run."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.prosecdef, p.proconfig, "
            "has_function_privilege('public', p.oid, 'EXECUTE') "
            "FROM pg_proc p WHERE p.proname='stewardship_leaders_without_user_v1'"
        )
        assert cursor.fetchall() == [
            (True, ["search_path=pg_catalog, public, pg_temp"], False)
        ]
    with (
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="permission denied"),
    ):
        read_leaders("no-session")


@pytest.mark.parametrize(
    "migration, refusal",
    [
        (MIGRATION, "Migration 0054"),
        (DIGESTS, "Migration 0057: a Users session definer is not installed"),
    ],
)
def test_the_check_block_refuses_a_wrongly_installed_definer(migration, refusal):
    """0054's and 0057's DO blocks raise once the definer is no longer one.

    0057 (#995) replaced the body to compare the session key's digest, so
    only 0057's check, the latest, passes on the real installation; 0054's
    now refuses its session comparison as well.
    """
    text = migration.read_text(encoding="utf-8")
    check = re.search(r"^DO \$check\$.*?^\$check\$;", text, re.M | re.S)[0]
    acl = re.search(r"^SELECT set_config\(.*?;$", text, re.M | re.S)
    if acl:
        # 0057 compares the grants with those it recorded first.
        check = acl[0] + "\n" + check
    with (
        pytest.raises(DatabaseError, match=refusal),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "ALTER FUNCTION public.stewardship_leaders_without_user_v1(text, uuid) "
            "SECURITY INVOKER"
        )
        cursor.execute(check)
    if migration is DIGESTS:
        # The real installation passes the latest check.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(check)


def page(browser, path=LEADERS_TAB):
    """The Users page, on its Leaders to add tab unless ``path`` says
    otherwise, as the signed-in browser sees it, under the web role."""
    with web():
        response = browser.get(path)
    assert response.status_code == 200, response.content
    return response.content.decode()


def leaders_region(body):
    """The leaders table's region of the Users page."""
    start = body.index('<section id="leaders-table"')
    return body[start : body.index("</section>", start)]


def test_the_leaders_tab_lists_the_leaders(deployment):
    """Selection, Member, Member DUID, Email, Ministries led; sorted on the
    server; the tab's label has their count, as on the other tabs (#3146)."""
    _store, browser = deployment
    body = page(browser)
    region = leaders_region(body)
    count = f'Leaders to add <span class="tabs-count">{len(LISTED)}</span></a>'
    assert count in body
    # Only the chosen tab's table is drawn.
    assert "users-table-title" not in body and "emails-table" not in body
    headings = re.findall(r"<th[^>]*scope=\"col\"[^>]*>(.*?)</th>", region, flags=re.S)
    labels = [re.sub(r"<[^>]+>", " ", heading) for heading in headings]
    order = ["Member", "Member DUID", "Email", "Ministries led"]
    assert len(labels) == len(order) + 1
    positions = [
        next(i for i, text in enumerate(labels) if name in text) for name in order
    ]
    assert positions == sorted(positions) and positions[0] == 1
    assert "data-select-all" in headings[0]
    for email in LISTED:
        assert f'name="email" value="{email}"' in region
    assert "staff@example.org" not in region and "inactive@example.org" not in region
    # The Ministries cell names every one, each name one unit (#2342;
    # Ministry 9 has the leader fixture's plain name).
    assert (
        '<span class="name-list"><span class="nowrap">Choir,</span> '
        '<span class="nowrap">Ministry 9</span></span>' in region
    )
    assert '<td class="numeric">901</td>' in region
    # Leaders with no usable address are counted in a muted line.
    assert "1 ParishSoft Ministry leader has no email address" in region
    # The bulk bar: Import selected waits for a tick, its visible reason in
    # the shared bar's reserved line (table-selection.html, which ui-v1.js
    # fills from the table's hint); Import all is available.
    assert re.search(r"data-bulk-action[^>]*>Import selected", region)
    assert (
        'data-missing-hint="Select at least one leader to use Import selected."'
        in region
    )
    assert 'data-selection-hint id="leaders-import-reason"' in region
    assert re.search(r'value="all"\s*>Import all', region)
    # Server sorting with its own prefix, and only its own tokens.
    by_email = leaders_region(page(browser, LEADERS_TAB + "&leaders_sort=-email"))
    assert by_email.index("shared@example.org") < by_email.index("ann@example.org")
    # The Member DUID column sorts too (kept at the Administrator's request,
    # 2026-10-12, #932): 3 (valid@), 900, 901, 904 ascending.
    by_duid = leaders_region(page(browser, LEADERS_TAB + "&leaders_sort=-member_duid"))
    assert (
        by_duid.index("parish@example.org")
        < by_duid.index("shared@example.org")
        < by_duid.index("ann@example.org")
        < by_duid.index("valid@example.org")
    )
    with web():
        assert browser.get(LEADERS_TAB + "&leaders_sort=role").status_code == 400
    # Each page view reads the leaders once, audited by the definer, the
    # Users tab's too, for this tab's count.
    assert listed().count() == 3
    assert count in page(browser, USERS)
    assert listed().count() == 4


def test_a_failed_leaders_read_leaves_the_users_table_usable(deployment, monkeypatch):
    """A database failure reading the leaders only puts a notice in their tab,
    whose count is left out, never 0 (#3146).

    The stand-in fails a real statement in its own savepoint, as
    ``read_leaders`` runs the definer, so the page's later audit and recheck
    still use the same connection.
    """
    from parishkit.stewardship.accounts import leader_import_views

    def failing(_session_key):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(leader_import_views, "read_leaders", failing)
    _store, browser = deployment
    body = page(browser, USERS)
    # The users table is drawn as usual, with its own actions.
    users_region = body[body.index('<section id="users-table"') :]
    assert "staff@example.org" in users_region[: users_region.index("</section>")]
    assert "New user" in body
    assert ">Leaders to add</a>" in body
    assert re.search(r'>Email leaders <span class="tabs-count">\d+</span></a>', body)
    region = leaders_region(page(browser))
    assert 'id="leaders-unavailable"' in region
    assert "could not be read just now" in region
    assert 'id="leader-import"' not in region and "Import all" not in region
    assert listed().count() == 0
    # The view itself is still audited.
    assert AuditEvent.objects.filter(event_type="portal_users_viewed").exists()


def test_import_selected_reviews_and_applies_one_change(deployment):
    """Two leaders become Ministry leader users in one audited change."""
    store, browser = deployment
    with web():
        response = post(
            browser,
            IMPORT,
            {"scope": "selected", "email": ["Shared@Example.org", "ann@example.org"]},
        )
    assert response.status_code == 200, response.content
    text = response.content.decode()
    # The review dialog's fragment (#750), never a page of its own.
    assert "data-review-answer" in text
    assert "<h1" not in text and "<html" not in text
    # Its one form is its own Apply ({% reviewapply %}).
    assert text.count("<form") == 1 and "data-review-apply-form" in text
    assert 'data-review-done="2 leaders imported at {time}."' in text
    # Every ticked leader is imported, nobody skipped: a confirmation
    # (#1356) that lists none of the rows the reader just ticked.
    assert 'data-review-title="Import 2 Ministry leaders?"' in text
    assert (
        '<p id="leader-import-summary">This adds the 2 chosen leaders as users' in text
    )
    assert "Example 1, Leader" not in text and "<table" not in text
    assert "Skipped" not in text
    # Nothing changed by reviewing.
    assert "ann@example.org" not in users(store)
    with web():
        applied = post(
            browser, USERS, {"action": "confirm", "preview": token(response)}
        )
    request = installed(store, applied)
    now = users(store)
    assert now["ann@example.org"] == ("Example 0, Leader", "ministry_leader")
    assert now["shared@example.org"] == ("Example 1, Leader", "ministry_leader")
    assert now["staff@example.org"][1] == "staff"
    assert request.request_schema == "users-patch-v10"
    # One audit entry naming the count, one per new user (by record ID).
    summary = AuditEvent.objects.get(
        event_type="user_leaders_import_requested", subject_id=request.pk
    )
    assert summary.auditcontext.context == {"outcome": "succeeded", "count": 2}
    added = {
        UUID(record["id"])
        for record in store.active().document()["sections"]["login_rules"]
        if record["values"]["email"] in {"ann@example.org", "shared@example.org"}
    }
    assert {
        event.subject_id
        for event in AuditEvent.objects.filter(event_type="user_leader_imported")
    } == added
    assert not AuditEvent.objects.filter(event_type="user_change_requested").exists()
    # Ministry leader only: no Administrator security alert.
    assert not PolicySecurityEvent.objects.filter(target="ann@example.org").exists()
    # The table now lists only the leader left.
    region = leaders_region(page(browser))
    assert 'value="parish@example.org"' in region
    assert 'value="ann@example.org"' not in region


def test_the_review_skips_users_and_leaders_no_longer_listed(deployment):
    """An existing user is never changed; an address not listed is skipped."""
    store, browser = deployment
    before = users(store)
    with web():
        response = post(
            browser,
            IMPORT,
            {
                "scope": "selected",
                "email": [
                    "staff@example.org",
                    "nobody@example.org",
                    "parish@example.org",
                ],
            },
        )
    text = response.content.decode()
    assert response.status_code == 200, text
    assert "1 new user" in text and "Example 4, Leader" in text
    assert "Already a user" in text and "No longer a ParishSoft" in text
    # Skipped rows are news: the full review, not a confirmation (#1356).
    assert "data-review-describedby" not in text
    assert 'data-review-title="Import 1 Ministry leader?"' in text
    with web():
        applied = post(
            browser, USERS, {"action": "confirm", "preview": token(response)}
        )
    installed(store, applied)
    after = users(store)
    assert after.pop("parish@example.org") == ("Example 4, Leader", "ministry_leader")
    assert after == before


def test_import_all_and_nothing_left(deployment):
    """Import all takes every listed leader; afterwards there is nothing to import."""
    store, browser = deployment
    with web():
        response = post(browser, IMPORT, {"scope": "all", "email": ["ann@example.org"]})
    text = response.content.decode()
    assert f"{len(LISTED)} new users" in text
    # Import all takes rows the page may not show: the full review (#1356),
    # each new user's Member DUID in its own column right after the Member
    # (Administrator, 2026-10-12, #932).
    assert "data-review-describedby" not in text
    assert re.search(r"Member</th>\s*<th[^>]*numeric[^>]*>Member DUID</th>", text)
    assert '<td class="numeric">900</td>' in text
    with web():
        applied = post(
            browser, USERS, {"action": "confirm", "preview": token(response)}
        )
    installed(store, applied)
    assert {email for email in users(store)} >= set(LISTED)
    region = leaders_region(page(browser))
    assert (
        "No ParishSoft Ministry leader is waiting for a user, so there is nothing"
        " to import." in region
    )
    assert re.search(
        r'disabled data-server-disabled aria-describedby="leaders-import-reason"'
        r"\s*>Import all",
        region,
    )
    # The shared reason line carries the empty-table reason.
    assert 'data-empty-hint="Nothing to import:' in region
    with web():
        response = post(browser, IMPORT, {"scope": "all"})
    text = response.content.decode()
    assert response.status_code == 200 and "Nobody to import" in text
    assert 'name="preview"' not in text


def imported(browser, emails):
    """The review of Import selected for these leaders."""
    with web():
        return post(browser, IMPORT, {"scope": "selected", "email": emails})


def confirmed(browser, review):
    """The import review's Apply."""
    with web():
        return post(browser, USERS, {"action": "confirm", "preview": token(review)})


def test_two_imports_at_once_are_both_applied(deployment):
    """Another import applied since the review stays, and so does the email step
    of this one, which emails only the leaders that it added (#4002)."""
    store, browser = deployment
    mine = imported(browser, ["ann@example.org"])
    installed(store, confirmed(browser, imported(browser, ["shared@example.org"])))
    _address, fields = email_step(mine)
    installed(store, confirmed(browser, mine))
    assert {"ann@example.org", "shared@example.org"} <= set(users(store))
    with web():
        step = post(browser, EMAILS, fields)
    assert step.status_code == 200, step.content
    text = step.content.decode()
    assert "ann@example.org" in text and "shared@example.org" not in text


@pytest.mark.parametrize("what", ["added", "deleted", "roles"])
def test_an_import_is_refused_when_its_review_no_longer_holds(deployment, what):
    """One of its leaders was added, or added and deleted again, or the campaign
    has other leader roles: nothing is imported, nor any role changed (#4002)."""
    store, browser = deployment
    review = imported(browser, ["ann@example.org", "shared@example.org"])
    if what == "roles":
        campaign = SystemConfiguration.objects.get().current_campaign_id
        operation = {
            "operation": "update",
            "section": "campaigns",
            "id": str(campaign),
            "values": {"ministry_leader_roles": ["Chairperson"]},
        }
        assert change(store, store.active(), uuid4(), [operation]).state == "applied"
    else:
        user_change(
            store,
            browser,
            "/admin/users/new/",
            {"email": "ann@example.org", "name": "Ann", "role": "staff"},
        )
    if what == "deleted":
        values = {
            "base_digest": store.active().digest,
            "user_id": user_id(store, "ann@example.org"),
        }
        with web():
            gone = post(browser, "/admin/users/deletion/", values)
        installed(store, gone)
    before, count = users(store), ConfigurationChangeRequest.objects.count()
    refused = confirmed(browser, review)
    assert refused.status_code == 409, refused.content
    assert refusal(refused)[0].startswith("After this review, one of these leaders")
    assert users(store) == before
    assert ConfigurationChangeRequest.objects.count() == count


def test_the_tab_says_when_nobody_leads(deployment):
    """No leader role held in ParishSoft is not "everyone is a user" (#3891)."""
    store, browser = deployment
    campaign_id = SystemConfiguration.objects.get().current_campaign_id
    result = change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(campaign_id),
                "values": {"ministry_leader_roles": ["Coordinator"]},
            }
        ],
    )
    assert result.state == "applied"
    region = leaders_region(page(browser))
    assert "whose role in the Ministry is Coordinator." in region
    assert 'data-empty-hint="Nothing to import: ParishSoft lists no leader' in region
    assert "already has one" not in region


EMAILS = "/admin/users/leader-emails/"
NEXT = "Next, you can review an email telling them how to sign in."
# The import answer's email step (#2419): its address and its two fields,
# inside a template, so the import's own Apply never posts them.
STEP = re.compile(r'<template data-review-next="([^"]+)"(.*?)>(.*?)</template>', re.S)


def email_step(response):
    """The import answer's email step: ``(address, its fields)``, or None."""
    found = STEP.search(response.content.decode())
    if found is None:
        return None
    return found[1], dict(re.findall(r'name="([^"]+)" value="([^"]+)"', found[3]))


def refusal(response):
    """A JSON refusal's message and fix, as the dialog shows them."""
    said = json.loads(response.content)["refusal"]
    return said["message"], said.get("fix") or ""


def import_and_apply(store, browser, emails=("Shared@Example.org", "ann@example.org")):
    """Import the chosen leaders through Users' Apply; the import's answer."""
    with web():
        response = post(browser, IMPORT, {"scope": "selected", "email": list(emails)})
    assert response.status_code == 200, response.content
    with web():
        applied = post(
            browser, USERS, {"action": "confirm", "preview": token(response)}
        )
    installed(store, applied)
    return response


def test_an_applied_import_goes_on_to_its_email_step(deployment):
    """The import names its email step; once applied, the step takes exactly
    the leaders that change added.

    #2419 (admin-portal "Import, then email"): Step 1 of 2 says the email
    follows and names the step's address with ``follow_on=import`` and the
    import's own request key, never an address, outside its own Apply's
    fields. The step is refused until the import is applied; then it reviews
    emailing exactly those leaders (the applied result) in the step's words,
    with the See the email sample, and its Apply records one request for
    them, marked only for its wording.
    """
    from django.core import signing

    from parishkit.stewardship.accounts import leader_email_views, user_views
    from parishkit.stewardship.jobs.leader_email_models import LeaderEmailRequest

    store, browser = deployment
    with web():
        response = post(
            browser,
            IMPORT,
            {"scope": "selected", "email": ["Shared@Example.org", "ann@example.org"]},
        )
    text = response.content.decode()
    assert response.status_code == 200, text
    # The confirmation's one sentence says what follows (#1356 still holds).
    assert re.search(
        r'<p id="leader-import-summary">This adds the 2 chosen leaders as users'
        rf"[^<]*{re.escape(NEXT)}<template",
        text,
    )
    assert 'data-review-step="Step 1 of 2: Import"' in text
    assert 'data-review-title="Import 2 Ministry leaders?"' in text
    assert 'data-review-done="2 leaders imported at {time}."' in text
    address, fields = email_step(response)
    assert address == EMAILS and set(fields) == {"follow_on", "import"}
    assert fields["follow_on"] == "import"
    # The key is the import's own: Users' Apply records the change under it.
    intent = signing.loads(token(response), salt=user_views.SALT)
    assert fields["import"] == intent["key"]
    # The template's fields are not the import's own: one preview only.
    assert text.count('name="preview"') == 1
    # Before the import is applied there is nobody to email from it.
    with web():
        early = post(browser, EMAILS, fields)
    assert early.status_code == 400
    assert refusal(early)[0].startswith("That import is not applied")
    with web():
        applied = post(
            browser, USERS, {"action": "confirm", "preview": token(response)}
        )
    installed(store, applied)
    # Not one email was asked for by the import.
    assert not LeaderEmailRequest.objects.exists()
    with web():
        review = post(browser, EMAILS, fields)
    body = review.content.decode()
    assert review.status_code == 200, body
    assert 'data-review-step="Step 2 of 2: Email"' in body
    assert (
        'data-review-title="2 leaders imported. Email them now about how to '
        'sign in?"' in body
    )
    assert 'data-review-cancel="Not now"' in body
    assert 'data-review-accept="Send 2 emails"' in body
    assert (
        'data-review-done="2 leaders imported at {imported} and emailed at {time}."'
        in body
    )
    assert "They are users now. Not now keeps them as users" in body
    assert "Nothing is sent until you choose Send 2 emails.</p>" in body
    assert "Each one sends again" not in body and "Skipped" not in body
    for email in ("ann@example.org", "shared@example.org"):
        assert f'data-room="{email}"' in body
    # See the email: the send's own compiled email, links shown as text.
    sample = body[body.index('<details class="disclosure email-sample"') :]
    assert "How to sign in" in sample and "When the campaign opens" in sample
    assert "href" not in sample and "https://" not in sample
    assert not LeaderEmailRequest.objects.exists()
    # The step's signed review carries its marker for wording only; its
    # Apply records one request for exactly the imported leaders.
    signed = signing.loads(token(review), salt=leader_email_views.SALT)
    assert signed["follow_on"] == "import"
    assert signed["addresses"] == ["ann@example.org", "shared@example.org"]
    with web():
        sent = post(browser, EMAILS, {"action": "confirm", "preview": token(review)})
    assert sent.status_code == 200, sent.content
    assert LeaderEmailRequest.objects.get().addresses == signed["addresses"]


def test_the_email_step_takes_only_its_own_applied_import(deployment):
    """The marker and key, and nothing else; an unknown key is no import."""
    from parishkit.stewardship.jobs.leader_email_models import LeaderEmailRequest

    store, browser = deployment
    response = import_and_apply(store, browser, ["ann@example.org"])
    _address, fields = email_step(response)
    with web():
        unknown = post(browser, EMAILS, {"follow_on": "import", "import": str(uuid4())})
        assert unknown.status_code == 400
        assert refusal(unknown)[0].startswith("That import is not applied")
        for posted in (
            fields | {"email": "ann@example.org"},
            {"follow_on": "import"},
            {"import": fields["import"]},
            fields | {"follow_on": "imports"},
            fields | {"import": "not a key"},
        ):
            assert post(browser, EMAILS, posted).status_code == 400, posted
        # Its own applied import's marker and key, and only those, review it.
        assert post(browser, EMAILS, fields).status_code == 200
    assert not LeaderEmailRequest.objects.exists()


def test_another_administrators_import_is_no_email_step(auth_service, google):
    """#2547's review: a second Administrator who posts the first one's real,
    applied import key is refused like an unknown key, and nothing is sent;
    the first Administrator's own step still reviews."""
    from parishkit.stewardship.jobs.leader_email_models import LeaderEmailRequest

    store = auth_service.store
    add_rules(
        store,
        address("staff@example.org", ("staff",)),
        address("second@example.org", ("administrator",)),
    )
    convert(store)
    leaders_source(store)
    browser, login = signed_in()
    assert login.status_code == 302
    response = import_and_apply(store, browser, ["ann@example.org"])
    _address, fields = email_step(response)
    google[0].update(email="second@example.org", sub="second-subject")
    second, login = signed_in()
    assert login.status_code == 302
    with web():
        refused = post(second, EMAILS, fields)
        assert refused.status_code == 400
        assert refusal(refused)[0].startswith("That import is not applied")
        assert post(browser, EMAILS, fields).status_code == 200
    assert not LeaderEmailRequest.objects.exists()


def test_only_a_leader_import_is_an_email_step(deployment):
    """#2547's review: a change that added a Ministry leader user some other
    way (New user) has no leader-import audit event, so its key is refused."""
    from parishkit.stewardship.jobs.leader_email_models import LeaderEmailRequest

    store, browser = deployment
    added = user_change(
        store,
        browser,
        "/admin/users/new/",
        {"email": "lee@example.org", "name": "Leader, Lee", "role": "ministry_leader"},
    )
    with web():
        refused = post(
            browser, EMAILS, {"follow_on": "import", "import": str(added.request_key)}
        )
    assert refused.status_code == 400
    assert refusal(refused)[0].startswith("That import is not applied")
    assert not LeaderEmailRequest.objects.exists()


def test_the_email_step_warns_again_once_a_leader_was_emailed(deployment):
    """#2547's review: once one of the imported leaders has an email request
    since the import (here from the email table; a Send whose answer was
    lost is the same), the step keeps the re-send warning."""
    store, browser = deployment
    response = import_and_apply(store, browser, ["ann@example.org"])
    _address, fields = email_step(response)
    with web():
        first = post(browser, EMAILS, fields)
    assert first.status_code == 200
    assert "Each one sends again" not in first.content.decode()
    with web():
        table = post(browser, EMAILS, {"email": "ann@example.org"})
        sent = post(browser, EMAILS, {"action": "confirm", "preview": token(table)})
        assert sent.status_code == 200, sent.content
        again = post(browser, EMAILS, fields)
    body = again.content.decode()
    assert again.status_code == 200, body
    assert 'data-review-step="Step 2 of 2: Email"' in body
    assert (
        "Nothing is sent until you choose Send 1 email. Each one sends again, so "
        "check Last emailed first." in body
    )


def test_the_full_import_review_also_says_the_email_step_follows(deployment):
    """Import all's full review names the step after its Apply sentence."""
    _store, browser = deployment
    with web():
        response = post(browser, IMPORT, {"scope": "all"})
    text = response.content.decode()
    assert response.status_code == 200, text
    assert f"Nothing changes until you choose Apply. {NEXT}<template" in text
    assert email_step(response)[0] == EMAILS
    assert f'data-review-title="Import {len(LISTED)} Ministry leaders?"' in text


@pytest.mark.parametrize(
    ("blocked", "said"),
    [
        ("paused", "Mail is paused, so email them from the Email leaders tab"),
        ("archived", "The campaign is archived, so no email follows."),
    ],
)
def test_no_email_step_is_promised_while_none_could_be_sent(
    deployment, monkeypatch, blocked, said
):
    """Paused mail, or an archived campaign: the review says so instead, and
    names no step; nor does an answer with nothing to apply."""
    from parishkit.stewardship.accounts import leader_email_views

    _store, browser = deployment
    if blocked == "paused":
        monkeypatch.setattr(leader_email_views, "mail_paused", lambda: True)
    else:
        monkeypatch.setattr(
            leader_email_views, "unavailable", lambda: leader_email_views.ARCHIVED
        )
    with web():
        response = post(browser, IMPORT, {"scope": "all"})
    text = response.content.decode()
    assert response.status_code == 200, text
    assert f"Nothing changes until you choose Apply. {said}" in text
    assert email_step(response) is None and NEXT not in text
    assert "data-review-step" not in text
    monkeypatch.undo()
    with web():
        nothing = post(browser, IMPORT, {"scope": "selected", "email": "x@example.org"})
    assert nothing.status_code == 200 and "Nobody to import" in nothing.content.decode()
    assert email_step(nothing) is None


def test_a_refused_email_step_says_the_leaders_were_imported(deployment, monkeypatch):
    """Mail paused after the import (#2419): the step's review, and an Apply
    refused after it, start with the import that was made and offer the step
    again rather than picking the leaders again."""
    from parishkit.stewardship.accounts import leader_email_views
    from parishkit.stewardship.jobs.leader_email_models import LeaderEmailRequest

    store, browser = deployment
    response = import_and_apply(store, browser, ["ann@example.org"])
    _address, fields = email_step(response)
    monkeypatch.setattr(leader_email_views, "mail_paused", lambda: True)
    with web():
        refused = post(browser, EMAILS, fields)
    assert refused.status_code == 400
    message, fix = refusal(refused)
    assert message.startswith("The leaders were imported. Mail is paused")
    assert "Email them now" in fix and "choose the leaders" not in fix
    monkeypatch.undo()
    with web():
        review = post(browser, EMAILS, fields)
    assert review.status_code == 200
    monkeypatch.setattr(leader_email_views, "mail_paused", lambda: True)
    with web():
        late = post(browser, EMAILS, {"action": "confirm", "preview": token(review)})
    assert late.status_code == 400
    message, fix = refusal(late)
    assert message.startswith("The leaders were imported. Mail is paused")
    assert "Email them now" in fix
    # The email table's own review keeps its own words.
    with web():
        own = post(browser, EMAILS, {"email": "ann@example.org"})
    assert refusal(own)[0].startswith("Mail is paused")
    assert not LeaderEmailRequest.objects.exists()


def test_the_import_form_is_checked(deployment):
    """CSRF, a known scope, valid addresses and at least one chosen."""
    _store, browser = deployment
    before = ConfigurationChangeRequest.objects.count()
    with web():
        assert browser.post(IMPORT, {"scope": "all"}).status_code == 403
        assert post(browser, IMPORT, {"scope": "some"}).status_code == 400
        assert post(browser, IMPORT, {"scope": "selected"}).status_code == 400
        assert (
            post(browser, IMPORT, {"scope": "selected", "email": "not an address"})
        ).status_code == 400
        assert post(browser, IMPORT, {"scope": "all", "name": "X"}).status_code == 400
        assert post(browser, IMPORT + "?scope=all", {"scope": "all"}).status_code == 400
        assert browser.get(IMPORT).status_code == 405
    assert ConfigurationChangeRequest.objects.count() == before


def test_import_selected_reviews_and_applies_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """``pk-admin``: the Leaders to add tab lists the leaders (personal data,
    so to --out); Import selected posts the ticked leaders and draws the review,
    whose Apply records the page's one configuration change (#2780)."""
    store = auth_service.store
    add_rules(store, address("staff@example.org", ("staff",)))
    convert(store)
    leaders_source(store)
    google[0].update(email="admin@example.org", sub="synthetic-google-subject")
    run = generic(auth_service, monkeypatch, tmp_path)
    _browser, secret, _ = paired(auth_service)
    code, page, summary = out(run, "get", "users", "tab=leaders", secret=secret)
    assert code == 0, summary
    chosen = form(page, "leader-import")
    assert chosen["target"]["page"] == "user_leader_import"
    [emails] = [field for field in chosen["fields"] if field["name"] == "email"]
    assert {choice["value"] for choice in emails["choices"]} == set(LISTED)
    code, review, summary = out(
        run,
        "post",
        "--from",
        run.save(page, "users"),
        "--form",
        "leader-import",
        "--submit",
        "scope=selected",
        "email=ann@example.org",
        secret=secret,
    )
    assert code == 0 and review["outcome"]["result"] == "none", summary
    assert "ann@example.org" not in users(store)
    before = ConfigurationChangeRequest.objects.count()
    code, landed, summary = out(
        run,
        "post",
        "--from",
        run.save(review, "review"),
        "--form",
        "leader-review-apply",
        secret=secret,
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert ConfigurationChangeRequest.objects.count() == before + 1
    request = ConfigurationChangeRequest.objects.latest("created_at")
    from parishkit.stewardship.accounts.configuration_installation import (
        install_request,
    )

    receipt = install_request(store, request_id=request.pk, correlation_id=uuid4())
    assert receipt.state == "applied"
    assert users(store)["ann@example.org"] == ("Example 0, Leader", "ministry_leader")
    for event_type in ("user_leaders_import_requested", "user_leader_imported"):
        assert AuditEvent.objects.filter(event_type=event_type).count() == 1


def test_the_local_seeders_leader_import_takes_the_pages_path(deployment, monkeypatch):
    """The local seed's finish step imports one leader as the page does (#1150).

    Under the real web login, with no open follow-up request, the first
    leader by address is chosen and imported by the Users page's review and
    Apply: one audited configuration change, applied by the installer (the
    seeder's wait stands in for the running installer here).
    """
    from types import SimpleNamespace

    from parishkit.stewardship.accounts.admin_session_store import SessionStore
    from parishkit.stewardship.accounts.authentication import runtime
    from parishkit.stewardship.accounts.configuration_installation import (
        install_request,
    )
    from parishkit.stewardship.local import seed_web, seeder

    store, browser = deployment
    waits = []

    def waiting(what, condition, **_options):
        """Keep the seeder's wait condition; the installer runs below."""
        assert condition() == "the leader import is still pending"
        waits.append(condition)
        return 0.0

    monkeypatch.setattr(seeder, "wait_until", waiting)
    request = seed_web.new_request(session=SessionStore(session_key=live_key(browser)))
    with web():
        email = seeder.import_leader_user(
            SimpleNamespace(admin_email="admin@example.org"), request, runtime()
        )
    assert email == "ann@example.org" and len(waits) == 1
    pending = ConfigurationChangeRequest.objects.latest("created_at")
    receipt = install_request(store, request_id=pending.pk, correlation_id=uuid4())
    assert receipt.state == "applied"
    assert waits[0]() is True
    assert users(store)[email] == ("Example 0, Leader", "ministry_leader")
    assert AuditEvent.objects.filter(
        event_type="user_leaders_import_requested"
    ).exists()
    assert AuditEvent.objects.filter(event_type="user_leader_imported").count() == 1


def test_unreadable_leaders_come_in_by_themselves(deployment, monkeypatch):
    """#1863: the notice never asks for a reload. Its passive status reads no
    leader, records no audit event and renews no sign-in. After the reader's
    own view it is ready at once (``retry``); the page's own re-read is
    audited marked automatic and renews no sign-in, and if the leaders
    still cannot be read it waits for newer ParishSoft data instead."""
    from parishkit.stewardship.accounts import leader_import_views
    from parishkit.stewardship.source.models import SourceCurrent

    real = leader_import_views.read_leaders

    def failing(_session_key):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(leader_import_views, "read_leaders", failing)
    _store, browser = deployment
    generation = SourceCurrent.objects.get().generation
    status = f"/admin/users/leaders/status/?shown={generation}"
    region = leaders_region(page(browser))
    assert (
        f'data-live-url="{status}&amp;retry=1" data-live-pending '
        'data-live-interval="60000"'
    ) in region
    assert "appear here by themselves" in region
    assert "reload" not in region.lower()
    viewed = AuditEvent.objects.filter(event_type="portal_users_viewed")
    events = AuditEvent.objects.count()
    activity = PortalSession.objects.get().last_activity_at
    with web():
        ready = browser.get(status + "&retry=1")
    assert ready.status_code == 200 and ready["Cache-Control"] == "no-store"
    assert '<a hidden data-live-follow data-reread href="#leaders-table">' in (
        ready.content.decode()
    )
    assert AuditEvent.objects.count() == events
    assert PortalSession.objects.get().last_activity_at == activity
    # Signed out (no session at all): refused, never answered ready.
    from django.test import Client

    with web():
        out = Client().get(status + "&retry=1")
    assert out.status_code == 403
    assert b"data-reread" not in out.content
    passive = {"HTTP_X_PARISHKIT_READ": "passive"}
    with web():
        again = browser.get(LEADERS_TAB, **passive)
    assert again.status_code == 200
    region = leaders_region(again.content.decode())
    # Still unreadable on the automatic read: wait for newer data.
    assert f'data-live-url="{status}" data-live-pending' in region
    assert PortalSession.objects.get().last_activity_at == activity
    automatic = AuditContext.objects.filter(event__in=viewed).values_list(
        "context", flat=True
    )
    assert [context.get("automatic") for context in automatic].count(True) == 1
    with web():
        waiting = browser.get(status)
    assert b"data-live-pending" in waiting.content
    assert b"data-reread" not in waiting.content
    # Readable again: the next automatic read draws the table, and the
    # leaders read is audited once, by its definer.
    monkeypatch.setattr(leader_import_views, "read_leaders", real)
    with web():
        shown = browser.get(LEADERS_TAB, **passive)
    assert 'id="leader-import"' in leaders_region(shown.content.decode())
    assert listed().count() == 1
    assert PortalSession.objects.get().last_activity_at == activity
