"""Retained chosen-Family test names exports and their capture's guards (#817).

``pk-admin test families-preview --names`` made these exports until #2780
retired it. The capture table, its SQL guards and the ``family_test_names``
export kind stay, so an export already made still renders and downloads
from its status page. A capture must be the review's own, by an
Administrator, in Testing mode, for the current draft, and must come with
its export request. ``retained`` builds a capture and its request as the
retired command did, through the ORM.
"""

import csv
import io
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.policy import Capability
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.work_locks import export_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.storage import enqueue
from parishkit.stewardship.reports.export_models import (
    ExportRequest,
    FamilyTestNamesSnapshot,
)
from parishkit.stewardship.reports.export_services import TASK_TYPE

from ..policy_factory import address
from .admin_cli_helpers.family_export import render, reports_root  # noqa: F401
from .auth_builders import signed_in
from .automation_builders import paired
from .task_logins import task_login
from .test_export_authorization_postgresql import add_policy
from .test_export_views_postgresql import restricted_download_pool
from .test_family_mail_test_postgresql import family_test  # noqa: F401
from .test_information_followup_postgresql import search
from .test_policy_postgresql import user
from .test_report_workspace_postgresql import read

pytestmark = pytest.mark.django_db(transaction=True)


def revision(family_test):  # noqa: F811
    """The fixture's email revision, from its page path."""
    return family_test[3].rstrip("/").rsplit("/", 1)[-1]


def retained(family_test, actor_id, rows, *, fmt="csv"):  # noqa: F811
    """A names capture and its export request, as the retired command made them.

    ``rows`` are the review's ``(duid, name)`` pairs, in its order.
    """
    harness = family_test[0]
    configuration_id = SystemConfiguration.objects.get().active_configuration_id
    correlation_id = uuid4()
    parameters = {"revision": revision(family_test), "duids": [d for d, _ in rows]}
    # One transaction, as the capture requires its request at commit.
    with export_transaction(harness.campaign.pk):
        snapshot = FamilyTestNamesSnapshot.objects.create(
            campaign_id=harness.campaign.pk,
            configuration_id=configuration_id,
            actor_id=actor_id,
            correlation_id=correlation_id,
            parameters=parameters,
            document={"rows": [{"duid": d, "name": name} for d, name in rows]},
            row_count=len(rows),
        )
        identifier = uuid4()
        task = enqueue(
            task_type=TASK_TYPE,
            domain_request_id=identifier,
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=identifier,
            admit=lambda *args: True,
        )
        return ExportRequest.objects.create(
            id=identifier,
            campaign_id=harness.campaign.pk,
            requester_id=actor_id,
            request_key=uuid4(),
            task_id=task.run_id,
            family_test_names_snapshot=snapshot,
            configuration_id=configuration_id,
            report="family_test_names",
            format=fmt,
            browser_timezone="UTC",
            parameters=parameters,
            authorization_scope={"capability": Capability.CAMPAIGN_REPORT.value},
            actor_id=actor_id,
            correlation_id=correlation_id,
        )


def test_a_retained_export_renders_and_downloads_from_its_page(
    auth_service,
    family_test,  # noqa: F811
    reports_root,  # noqa: F811
    settings,
):
    """The worker renders the CSV; the status page offers it for download.

    The status page's trail runs through Try this email as real Families
    (Send to chosen Families before #3227) for the email, so its crumb is
    the way back and no "Return to" repeats it (#1345).
    """
    _, _, row = paired(auth_service)
    made = retained(family_test, row.principal_id, [(1, "Example"), (999999, "")])
    render(auth_service, reports_root, made.pk)
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        status, body = read(browser, reverse("admin:report_export", args=[made.pk]))
    assert status.status_code == 200
    families = reverse("admin:campaign_mail_families", args=[revision(family_test)])
    crumb = f'<li><a href="{families}">Try this email as real Families</a></li>'
    assert crumb.encode() in body
    assert b"Return to " not in body
    download = reverse("admin:report_export_download", args=[made.pk])
    with restricted_download_pool(settings):
        response, payload = search(browser, download, {})
    assert response.status_code == 200
    # Exactly the table, as the XLSX and PDF (#966): no metadata columns.
    rows = list(csv.reader(io.StringIO(payload.decode("utf-8-sig"))))
    assert rows == [["Family", "Family DUID"], ["Example", "1"], ["", "999999"]]


def test_the_constraint_still_refuses_a_png_names_export(auth_service, family_test):  # noqa: F811
    """export_report_known admits the names only as CSV, XLSX or PDF (#966).

    Migration 0049 widened that one arm; PNG, which the format constraint
    allows for charts, stays refused for this kind. The probe copies a real
    names request with only its identities and format changed, with triggers
    off for that one savepoint (session_replication_role), so the request
    guard's binding check cannot answer first; CHECK constraints still run.
    """
    from django.db import IntegrityError, connection, transaction

    _, _, row = paired(auth_service)
    made = retained(family_test, row.principal_id, [(1, "Example")], fmt="pdf").pk
    copy = (
        "INSERT INTO stewardship_export_request SELECT (jsonb_populate_record("
        "r, jsonb_build_object('id', %s::uuid, 'request_key', %s::uuid,"
        " 'task_id', %s::uuid,"
        " 'format', %s))).* FROM stewardship_export_request r WHERE r.id=%s"
    )
    replica = "SET LOCAL session_replication_role = replica"
    # The savepoint is inside the raises block, so it rolls back first.
    with (
        pytest.raises(IntegrityError, match="export_report_known"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(replica)
        cursor.execute(copy, [*(str(uuid4()) for _ in range(3)), "png", made])
    # The same copy as XLSX is admitted, so the refusal is the format's.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(replica)
        cursor.execute(copy, [*(str(uuid4()) for _ in range(3)), "xlsx", made])
        assert cursor.rowcount == 1
        transaction.set_rollback(True)


def test_the_names_capture_is_guarded_in_sql(auth_service, family_test):  # noqa: F811
    """SQL refuses a capture that is not the review's, or not an Administrator's.

    It also refuses one in Production mode, for a campaign that is not a
    draft, or by a Staff member; none leaves a capture or an export request.
    """
    from django.db import IntegrityError, InternalError, connection, transaction

    from parishkit.stewardship.accounts.policy_models import PortalUser

    harness = family_test[0]
    runtime = SystemConfiguration.objects.get()
    _, _, row = paired(auth_service)
    good = {
        "campaign_id": harness.campaign.pk,
        "configuration_id": runtime.active_configuration_id,
        "actor_id": row.principal_id,
        "correlation_id": uuid4(),
        "parameters": {"revision": revision(family_test), "duids": [1]},
        "document": {"rows": [{"duid": 1, "name": "Example"}]},
        "row_count": 1,
    }
    bad = [
        {"actor_id": uuid4()},
        {"parameters": {"revision": revision(family_test), "duids": [1, 1]}},
        {"parameters": {"revision": "x", "duids": [1]}},
        {"document": {"rows": [{"duid": 2, "name": "Example"}]}},
        {"document": {"rows": [{"duid": 1, "name": 5}]}},
        {"document": {"rows": [{"duid": 1, "name": "A", "code": "x"}]}},
        {"document": {"rows": []}},
        {"row_count": 2},
    ]
    for change in bad:
        expected = "unavailable" if "actor_id" in change else "does not match"
        with (
            pytest.raises((IntegrityError, InternalError), match=expected),
            transaction.atomic(),
        ):
            FamilyTestNamesSnapshot.objects.create(**(good | change))
    # A well-formed capture passes the insert guard, but with no export
    # request it is refused at commit.
    with (
        pytest.raises((IntegrityError, InternalError), match="requires its request"),
        transaction.atomic(),
    ):
        FamilyTestNamesSnapshot.objects.create(**good)
    assert not FamilyTestNamesSnapshot.objects.exists()

    # The same well-formed capture is unavailable outside Testing mode or
    # for a campaign that is no longer a draft. The guard reads the mode
    # and the campaign state, so each is set, with the tables' own guards
    # off, inside the refused transaction, which rolls the change back.
    for table, change in (
        ("stewardship_system_configuration", "mode='production'"),
        ("stewardship_campaign", "state='active'"),
    ):
        with (
            pytest.raises((IntegrityError, InternalError), match="unavailable"),
            transaction.atomic(),
        ):
            with connection.cursor() as cursor:
                cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
                cursor.execute(f"UPDATE {table} SET {change}")
                cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")
            FamilyTestNamesSnapshot.objects.create(**good)
    assert SystemConfiguration.objects.get().mode == "testing"
    harness.campaign.refresh_from_db()
    assert harness.campaign.state == "draft"

    # A Staff member, under a policy that grants the role, cannot capture
    # names: only an Administrator can. The Administrator, under the same
    # new configuration, still passes the insert guard (the control).
    admin_user = PortalUser.objects.get(pk=row.principal_id)
    add_policy(
        (auth_service.store, admin_user, None, None),
        address("staff@example.org", ("staff",)),
    )
    staff = user("staff@example.org")
    current = good | {
        "configuration_id": SystemConfiguration.objects.get().active_configuration_id
    }
    for actor, expected in (
        (staff.pk, "unavailable"),
        (row.principal_id, "requires its request"),
    ):
        with (
            pytest.raises((IntegrityError, InternalError), match=expected),
            transaction.atomic(),
        ):
            FamilyTestNamesSnapshot.objects.create(**(current | {"actor_id": actor}))
    # No refusal left a capture or an export request behind.
    assert not FamilyTestNamesSnapshot.objects.exists()
    assert not ExportRequest.objects.filter(report="family_test_names").exists()
