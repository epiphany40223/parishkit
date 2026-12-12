"""The Family pledges designation in PostgreSQL and on the pages (#3018).

Individual Family pledges, Family codes and Open form are for Administrators
(by role) and for Staff users an Administrator designates. These cases cover
what a unit test cannot: migration 0228's ``stewardship_pledges_authorized_v1``
and the export request recheck that reads it, the users projection carrying
the designation through Edit user, and the real pages a Staff member opens
with and without it.
"""

from dataclasses import asdict
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models import F
from django.urls import reverse

from parishkit.stewardship.accounts.policy_models import AddressRule, PortalUser
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.export_models import ExportRequest

from ..policy_factory import address
from ..test_financial_answers import CHECK, OPTIONS
from .admin_cli_helpers.generic import form, generic, out
from .auth_builders import signed_in
from .automation_builders import as_staff, paired
from .response_builders import activate_response_service
from .test_background_grants_postgresql import task_login
from .test_financial_report_postgresql import pledge
from .test_financial_source_postgresql import financial_source
from .test_information_followup_postgresql import search
from .test_report_workspace_postgresql import read as get
from .test_response_http_postgresql import load_form
from .test_runtime_auth_grants_postgresql import web_login
from .user_builders import (
    add_rules,
    convert,
    designate,
    identity,
    review,
    user_change,
    user_id,
    users,
)

pytestmark = pytest.mark.django_db(transaction=True)
# The role refusal naming the designation (overview spec, "Family pledges
# designation").
REFUSAL = b"designated to see individual Family pledges"
NOTICE = b"Individual Family pledges are shown only to people designated"


def authorized(user):
    """``stewardship_pledges_authorized_v1`` for one portal user."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.stewardship_pledges_authorized_v1(%s)", [user])
        return cursor.fetchone()[0]


def rule_of(email):
    """The active configuration's projected rule for ``email``."""
    active = SystemConfiguration.objects.get().active_configuration_id
    return AddressRule.objects.get(configuration_id=active, email=email)


def staff_session(monkeypatch, pledges):
    """Make the pk-admin session's principal Staff, designated or not.

    ``as_staff`` patches the shared admission; Financial stewardship
    imported its own name for it, so it is pointed at the same one.
    """
    from parishkit.stewardship.accounts import sessions
    from parishkit.stewardship.reports import financial_views

    as_staff(monkeypatch, pledges=pledges)
    monkeypatch.setattr(
        financial_views, "authenticated_admin", sessions.authenticated_admin
    )


def request_authorized(user, report):
    """The export request recheck for a request ``user`` made of ``report``."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_export_request_authorized_v1(%s,"
            " jsonb_populate_record(NULL::stewardship_export_request,"
            " jsonb_build_object('requester_id', %s::text, 'report', %s)))",
            [user, str(user), report],
        )
        return cursor.fetchone()[0]


@pytest.fixture
def staff_users(auth_service, google):
    """A users deployment: the Administrator, a Staff user and a leader."""
    store = auth_service.store
    add_rules(
        store,
        address("staff@example.org", ("staff",)),
        address("leader@example.org", ("ministry_leader",)),
    )
    convert(store)
    browser, login = signed_in()
    assert login.status_code == 302
    return store, browser


def test_the_designation_follows_role_rule_and_disabled_identity(staff_users):
    """Administrators hold it by role, Staff only when designated, never a
    Ministry leader or a disabled identity; the export recheck agrees."""
    store, _ = staff_users
    admin = PortalUser.objects.get(email="admin@example.org").pk
    staff = identity("staff@example.org").pk
    leader = identity("leader@example.org").pk
    assert authorized(admin) is True
    assert authorized(staff) is False and authorized(leader) is False
    assert authorized(uuid4()) is False
    # The upgrade designates nobody: the column is false on every row.
    assert not AddressRule.objects.filter(pledges=True).exists()
    for report in ("financial", "family_directory", "postal_outreach"):
        assert request_authorized(staff, report) is False, report
        assert request_authorized(admin, report) is True, report
    # Campaign reporting itself stays every Staff member's.
    assert request_authorized(staff, "participation") is True
    designate(store, "staff@example.org", True)
    rule = rule_of("staff@example.org")
    assert rule.pledges is True and rule.role == "staff"
    assert authorized(staff) is True
    assert request_authorized(staff, "financial") is True
    # Taken away again: the key goes, and with it the access.
    designate(store, "staff@example.org", False)
    assert rule_of("staff@example.org").pledges is False
    assert authorized(staff) is False
    # A disabled identity holds nothing, even designated (and stays disabled).
    designate(store, "staff@example.org", True)
    assert authorized(staff) is True
    PortalUser.objects.filter(pk=staff).update(disabled=True, version=F("version") + 1)
    assert authorized(staff) is False


def test_edit_user_designates_staff_and_reviews_the_change(staff_users):
    """Edit user's box designates a Staff user: Review says "Family pledges:
    No → Yes" with the sentence saying what it shows, Apply records one
    audited configuration change, and the projection holds it."""
    store, browser = staff_users
    path = f"/admin/users/{user_id(store, 'staff@example.org')}/edit/"
    values = {"name": "Staff", "role": "staff", "pledges": "on"}
    body = review(store, browser, path, values).content.decode()
    assert "Family pledges:" in body and "No" in body and "Yes" in body
    assert "Family codes and Open form" in body
    before = AuditEvent.objects.filter(event_type="user_change_requested").count()
    user_change(store, browser, path, values)
    assert (
        AuditEvent.objects.filter(event_type="user_change_requested").count()
        == before + 1
    )
    entry = next(
        record["values"]
        for record in store.active().document()["sections"]["login_rules"]
        if record["values"]["email"] == "staff@example.org"
    )
    assert entry["pledges"] is True
    assert rule_of("staff@example.org").pledges is True
    # The Users table marks the designated row with its chip.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        listing = browser.get("/admin/users/").content.decode()
    assert listing.count('<span class="status-badge">Family pledges</span>') == 1
    # A move to Ministry leader drops it (the box is not sent for that role).
    user_change(store, browser, path, {"name": "Staff", "role": "ministry_leader"})
    assert rule_of("staff@example.org").pledges is False
    # A box posted for a Ministry leader is dropped by the page, so the
    # review changes nothing.
    leader = f"/admin/users/{user_id(store, 'leader@example.org')}/edit/"
    answer = review(
        store,
        browser,
        leader,
        {
            "name": users(store)["leader@example.org"][0],
            "role": "ministry_leader",
            "pledges": "on",
        },
    )
    assert answer.status_code != 200 and b"Nothing has changed" in answer.content


def test_staff_see_totals_and_no_pledge_until_designated(response_service, google):
    """Financial stewardship keeps its totals for every Staff member; its
    Family table, filters and export, Pledges and the Family codes need the
    designation, and a crafted filter gets the role refusal naming it."""
    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    store = harness.service.store
    add_rules(store, address("staff@example.org", ("staff",)))
    convert(store)
    google[0].update(email="staff@example.org", sub="staff-subject")
    browser, login = signed_in()
    assert login.status_code == 302
    route = reverse("admin:financial_report")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(browser, route)
        assert response.status_code == 200
        # The totals stay (the one Family's pledge is the whole total, an
        # aggregate the issue accepts); the Family table does not.
        assert NOTICE in body and b"$1,234.50" in body and b"<table" not in body
        assert b'id="table-filters"' not in body and b'id="table-export"' not in body
        # A filter from no page of theirs: the role refusal names it.
        response, body = search(browser, route, {"search": "Example"})
        assert response.status_code == 403 and REFUSAL in body
        response, body = get(browser, reverse("admin:pledges_to_enter"))
        assert response.status_code == 403 and REFUSAL in body
        # The directory without codes, Open form or downloads.
        response, body = get(browser, reverse("admin:family_directory"))
        assert response.status_code == 200
        assert b"open-form" not in body and b'id="table-export"' not in body
        assert b"Downloads hold Family codes" in body
        response, body = search(
            browser, reverse("admin:family_directory"), {"exact_code": "ABCD-EFGH"}
        )
        assert response.status_code == 403 and REFUSAL in body
    designate(store, "staff@example.org", True)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(browser, route)
        assert response.status_code == 200
        assert NOTICE not in body and b"<table" in body
        assert b'id="table-export"' in body
        assert get(browser, reverse("admin:pledges_to_enter"))[0].status_code == 200
        response, body = get(browser, reverse("admin:family_directory"))
        assert b"open-form" in body and b'id="table-export"' in body


def test_an_automation_session_follows_the_designation(
    response_service, auth_service, google, monkeypatch, tmp_path
):
    """A pk-admin session acts as its user: without the designation the
    Financial stewardship page has no export form, and posting one saved
    earlier is refused and makes nothing (#3018)."""
    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    code, page, summary = out(run, "get", "financial_report", secret=secret)
    assert code == 0, summary
    assert form(page, "table-export")
    staff_session(monkeypatch, False)
    code, plain, summary = out(run, "get", "financial_report", secret=secret)
    assert code == 0, summary
    assert "table-export" not in {item["id"] for item in plain["forms"]}
    code, _, summary = out(
        run,
        "post",
        "--from",
        run.save(page, "page"),
        "--form",
        "table-export",
        "--submit",
        "format=csv",
        "--yes",
        secret=secret,
    )
    assert code == 1 and summary["error"]["code"] == "denied", summary
    assert not ExportRequest.objects.exists()
    # The designation gives it back.
    staff_session(monkeypatch, True)
    code, page, summary = out(run, "get", "financial_report", secret=secret)
    assert code == 0 and form(page, "table-export"), summary


def test_only_a_staff_row_may_carry_the_designation(staff_users):
    """``address_rule_pledges`` is NULL-safe (#3018 review): a sign-in
    rule's row, whose role is NULL, is refused ``pledges`` too, as is any
    role but Staff. Triggers are off for the copy, so only the checks
    judge it."""
    from django.db import IntegrityError, transaction

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conname='address_rule_pledges'"
        )
        assert "COALESCE(role" in cursor.fetchone()[0]
        # The users swap kept the sign-in rules' configuration, whose rows
        # have no role; the users list's rows have one.
        cursor.execute(
            "SELECT count(*) FILTER (WHERE role IS NULL),"
            " count(*) FILTER (WHERE role='administrator')"
            " FROM stewardship_address_rule"
        )
        assert all(cursor.fetchone())
    for role in ("role IS NULL", "role='administrator'"):
        with (
            pytest.raises(IntegrityError, match="address_rule_pledges"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute("SET LOCAL session_replication_role = replica")
            cursor.execute(
                "INSERT INTO stewardship_address_rule"
                " SELECT (jsonb_populate_record(r, jsonb_build_object("
                "'id', gen_random_uuid(), 'pledges', true))).*"
                f" FROM stewardship_address_rule r WHERE {role} LIMIT 1"
            )


def test_undesignated_staff_cannot_open_a_familys_form_or_tab(response_service, google):
    """Open form, its SQL sign-in and the hub's Financial tab need the
    Family pledges designation (#3018): a direct post gets Open form's
    plain refusal, audited as denied, the assisted sign-in refuses the Staff
    member's live Admin session, and ``?tab=financial`` falls back to the
    Timeline tab with no pledge drawn. Designated, each works."""
    from django.db import transaction

    from parishkit.stewardship.accounts.family_authentication import _mint_session
    from parishkit.stewardship.accounts.models import PortalSession
    from parishkit.stewardship.campaigns.credential_models import (
        FamilyCampaign,
        FamilySession,
    )

    from .test_family_login_sql_postgresql import fresh_key

    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    store = harness.service.store
    add_rules(store, address("staff@example.org", ("staff",)))
    convert(store)
    google[0].update(email="staff@example.org", sub="staff-subject")
    browser, login = signed_in()
    assert login.status_code == 302
    staff = PortalUser.objects.get(email="staff@example.org").pk
    portal = PortalSession.objects.get(principal_id=staff, revoked_at__isnull=True)
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    digests = harness.service.mac.lookups(harness.campaign.pk, harness.code)
    timeline = reverse("admin:timeline", args=[family.pk])
    open_form = f"/admin/reports/families/{family.pk}/open-form/"
    csrf = {"csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value}

    def assisted():
        """Open form's SQL sign-in for the Staff member's session, as web."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            return _mint_session(
                fresh_key(), family.pk, digests=digests, assisted_session=portal.pk
            )

    sessions = FamilySession.objects.count()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        # Open form's one plain refusal, which gives no reason (#529),
        # audited as denied.
        response = browser.post(open_form, csrf)
        assert response.status_code == 403
        assert b"Open form not available" in response.content
        assert b'name="handoff"' not in response.content
    denied = AuditEvent.objects.get(event_type="family_form_opened")
    assert denied.actor_id == staff and denied.subject_id == family.pk
    assert denied.auditcontext.context == {"outcome": "denied"}
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(browser, timeline + "?tab=financial")
        assert response.status_code == 200
        assert b'id="hub-financial-content"' not in body and b"1,234.50" not in body
    assert assisted() is None
    assert FamilySession.objects.count() == sessions
    designate(store, "staff@example.org", True)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response = browser.post(open_form, csrf)
        assert response.status_code == 200 and b'name="handoff"' in response.content
        response, body = get(browser, timeline + "?tab=financial")
        assert b'id="hub-financial-content"' in body and b"1,234.50" in body
    assert assisted() is not None


def test_undesignated_staff_capture_no_financial_export(response_service, google):
    """The financial capture trigger refuses an undesignated Staff member's
    direct insert (#3018), as the service does; designated, the service's
    capture is admitted."""
    from django.db import DatabaseError

    from parishkit.stewardship.reports.export_models import FinancialExportSnapshot
    from parishkit.stewardship.reports.financial import FinancialQuery
    from parishkit.stewardship.reports.financial_exports import (
        create_financial_export,
    )

    from .test_policy_postgresql import user

    harness = response_service
    financial_source(harness, modules=["financial"], options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
    store = harness.service.store
    add_rules(store, address("staff@example.org", ("staff",)))
    convert(store)
    google[0].update(email="staff@example.org", sub="staff-subject")
    assert signed_in()[1].status_code == 302
    staff = PortalUser.objects.get(email="staff@example.org").pk
    # The Administrator never signed in here; a seeded portal user holds
    # the configured administrator rule.
    admin = user("admin@example.org").pk

    def export(actor):
        """Queue one financial export through the service, as web."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            return create_financial_export(
                store,
                actor,
                campaign_id=harness.campaign.pk,
                query=FinancialQuery(),
                format="csv",
                browser_timezone="UTC",
                request_key=uuid4(),
            )

    def insert(actor, parameters):
        """A capture row inserted directly, as web, bypassing the service,
        under the active configuration."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            return FinancialExportSnapshot.objects.create(
                campaign_id=harness.campaign.pk,
                configuration_id=SystemConfiguration.objects.get().active_configuration_id,
                actor_id=actor,
                correlation_id=uuid4(),
                parameters=parameters,
            )

    export(admin)
    parameters = FinancialExportSnapshot.objects.get().parameters
    with pytest.raises(PermissionError):
        export(staff)
    with pytest.raises(DatabaseError, match="capture is unavailable"):
        insert(staff, parameters)
    assert FinancialExportSnapshot.objects.count() == 1
    # Designated, the service's capture (with its request) is admitted.
    designate(store, "staff@example.org", True)
    assert export(staff).requester_id == staff


def test_migration_0228s_check_refuses_the_older_definitions():
    """0228's closing DO block refuses to commit while the pledges check
    is the NULL-unsafe one or the Timeline export arm lacks the
    designation recheck (#3018 review), and passes over 0228's own."""
    import re
    from pathlib import Path

    from django.db import DatabaseError, transaction

    root = Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema"
    text = (root / "migrations/0228_family_pledges.sql").read_text(encoding="utf-8")
    block = text[text.index("DO $check$") :]
    older = (root / "migrations/0144_staff_timeline_export.sql").read_text(
        encoding="utf-8"
    )
    start = older.index(
        "CREATE OR REPLACE FUNCTION public.stewardship_export_request_authorized_v1("
    )
    arm = older[start : older.index("$$;", start) + 3]
    # 0144's body plus 0228's arm for the code-bearing downloads: only the
    # Timeline recheck is missing.
    arm = arm.replace(
        "        ELSE stewardship_export_authorized_v1(user_uuid) END",
        "        WHEN request.report IN ('financial','family_directory',"
        "'postal_outreach') THEN\n"
        "            stewardship_pledges_authorized_v1(user_uuid)\n"
        "        ELSE stewardship_export_authorized_v1(user_uuid) END",
    )
    assert "stewardship_pledges_authorized_v1(user_uuid)" in arm
    assert "a.configuration_id=request.configuration_id" not in arm
    constraint = (
        'ALTER TABLE "stewardship_address_rule" DROP CONSTRAINT "address_rule_pledges";'
        ' ALTER TABLE "stewardship_address_rule" ADD CONSTRAINT'
        ' "address_rule_pledges" CHECK ((NOT "pledges" OR "role" = \'staff\'))'
    )
    for stale in (arm, constraint):
        with transaction.atomic(), connection.cursor() as cursor:
            # The grants the block compares, as the file records them.
            cursor.execute(
                re.search(
                    r"^SELECT set_config\('stewardship\.migration_0228_acl'.*?;$",
                    text,
                    re.M | re.S,
                )[0]
            )
            cursor.execute(block)
            cursor.execute(stale)
            with (
                pytest.raises(DatabaseError, match="Migration 0228"),
                transaction.atomic(),
            ):
                cursor.execute(block)
            transaction.set_rollback(True)
