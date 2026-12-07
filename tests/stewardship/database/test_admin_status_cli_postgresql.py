"""The read-only status commands of ``pk-stewardship admin`` (ADM-11 PR 3).

Process admission is replaced by the test's own Django assembly, as in
test_admin_cli_postgresql.py; everything after it is the real command line
on the restricted web login: the session's admission, each read through the
function its page uses, the recheck, the page's own view event, and parity
with the pages' own answers. #2780 retired ``task list``, ``task show``,
``mail queue`` and ``send history``, and with them this file's ``--watch``
cases; test_admin_generic_mail_postgresql.py reads their pages.
"""

import json
import secrets
from uuid import UUID, uuid4

import pytest

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.automation_models import (
    AutomationLogin,
    AutomationSession,
)
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy import current_principal
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import ScheduleDefinition

from .admin_cli_helpers.status import admin, one, runner, session, views  # noqa: F401
from .campaign_builders import add_draft
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_status_reads_the_home_summary_and_audits_it_once(admin, google):  # noqa: F811
    """The home page's read, counts only, audited as the page is."""
    store = admin.service.store
    _, row, _ = add_draft(store, store.active(), uuid4())
    secret = session(admin, scope="read-only")
    before = views("dashboard_viewed")
    code, document = one(admin, "status", secret=secret)
    assert code == 0 and document["ok"] and document["final"], document
    result = document["result"]
    assert result["mode"] == "testing"
    assert result["campaign"]["id"] == row["id"]
    assert result["campaign"]["state"] == "draft"
    assert result["tasks"]["delivery_unknown"] == 0
    # The status bar's two review-needed counts, per mode (#1576).
    assert result["tasks"]["delivery_review"] == 0
    assert result["tasks"]["delivery_review_other"] == 0
    assert result["presence"] == {"count": 0}
    assert result["offsite_backup"] == {"state": "unset"}
    # The approval itself is an unacknowledged automation notice: a count.
    assert result["automation_notices"] >= 1
    assert set(result) == set(admin_cli.BY_NAME["status"].result_fields)
    # The page's own view event, attributed to the approving Administrator.
    assert views("dashboard_viewed") == before + 1
    assert AuditEvent.objects.filter(
        event_type="dashboard_viewed",
        actor_id=AutomationSession.objects.get().principal_id,
    ).exists()
    assert "admin@example.org" not in json.dumps(document)


def test_a_read_never_records_activity_on_its_command_session(admin, google):  # noqa: F811
    """Passive admission: a read-only session reads, and nothing is renewed."""
    secret = session(admin, scope="read-only")
    code, _ = one(admin, "status", secret=secret)
    assert code == 0
    command = PortalSession.objects.get(
        pk__in=AutomationLogin.objects.values("portal_session_id")
    )
    # Inserted at version 1 and closed at exit (version 2); a renewal of
    # its activity would have made it 3.
    assert command.revoked_at is not None and command.version == 2


def test_heartbeat_never_revives_an_ended_command_session(admin, google):  # noqa: F811
    """A command session already revoked is not renewed."""
    secret = session(admin)
    code, _ = one(admin, "status", secret=secret)
    assert code == 0
    command = PortalSession.objects.get(
        pk__in=AutomationLogin.objects.values("portal_session_id")
    )
    assert command.revoked_at is not None
    assert automation.heartbeat(command) is False


def test_schedule_show_reads_the_applied_schedules(admin, google):  # noqa: F811
    """The campaign's window, editability, version and resolved schedules."""
    store = admin.service.store
    _, row, _ = add_draft(store, store.active(), uuid4())
    secret = session(admin, scope="read-only")
    code, document = one(admin, "schedule", "show", secret=secret)
    assert code == 0, document
    result = document["result"]
    assert result["campaign_id"] == row["id"]
    assert result["version"] == store.active().digest
    assert result["editable"] is True
    assert result["window"]["timezone"]
    definition = ScheduleDefinition.objects.get()
    [schedule] = result["schedules"]
    assert schedule["id"] == str(definition.pk)
    assert schedule["kind"] == "initial"
    assert schedule["resolved"][0]["due_at"].endswith("+00:00")
    # The explicit campaign gives the same answer; an unknown one does not.
    code, again = one(admin, "schedule", "show", "--campaign", row["id"], secret=secret)
    assert code == 0 and again["result"] == result
    code, document = one(
        admin, "schedule", "show", "--campaign", str(uuid4()), secret=secret
    )
    assert code == 1 and document["error"]["code"] == "not_available"


def test_an_ended_session_is_exit_5_for_every_read(admin, google):  # noqa: F811
    """Revoked between commands: each read refuses before reading."""
    secret = session(admin)
    row = AutomationSession.objects.get()
    actor = current_principal(admin.service.store, row.principal_id)
    automation.revoke(row.pk, actor, reason="revoked_by_owner")
    for argv in (("status",), ("schedule", "show")):
        code, document = one(admin, *argv, secret=secret)
        assert code == 5 and document["error"]["code"] == "session_ended", argv


def test_an_unknown_secret_reads_nothing(admin, google):  # noqa: F811
    """No session, no read and no view event."""
    before = views("dashboard_viewed")
    code, document = one(admin, "status", secret=secrets.token_urlsafe(32))
    assert code == 5 and document["error"]["code"] == "session_missing"
    assert views("dashboard_viewed") == before
    assert UUID(document["correlation_id"])


def test_schedule_show_during_a_restore_review_is_unavailable(admin, google):  # noqa: F811
    """A restore under review withholds the read: exit 3, retry later."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    from .auth_builders import unguarded

    store = admin.service.store
    add_draft(store, store.active(), uuid4())
    secret = session(admin)
    with unguarded():
        SystemConfiguration.objects.update(restore_review_required=True)
    for argv in (("schedule", "show"), ("status",)):
        code, document = one(admin, *argv, secret=secret)
        assert code == 3 and document["error"]["code"] == "unavailable", argv


def test_schedule_show_without_a_campaign_is_not_available(admin, google):  # noqa: F811
    """No current campaign: nothing to show, exit 1."""
    secret = session(admin)
    code, document = one(admin, "schedule", "show", secret=secret)
    assert code == 1 and document["error"]["code"] == "not_available"
