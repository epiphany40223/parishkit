"""The read-only status commands of ``pk-stewardship admin`` (ADM-11 PR 3).

Process admission is replaced by the test's own Django assembly, as in
test_admin_cli_postgresql.py; everything after it is the real command line
on the restricted web login: the session's admission, each read through the
function its page uses, the recheck, and parity with the page's own
answer. #2780 retired ``status``, ``task list``,
``task show``, ``mail queue``, ``send history`` and ``schedule show``, and
with them this file's ``--watch`` cases, and then ``report list``, so
``history list`` is the read these admission cases run (``report
participation`` the one a restore review withholds);
test_admin_generic_postgresql.py and test_admin_generic_mail_postgresql.py
read the retired reads' pages.
"""

import secrets
from uuid import UUID, uuid4

import pytest

from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.automation_models import (
    AutomationLogin,
    AutomationSession,
)
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy import current_principal

from .admin_cli_helpers.status import admin, one, runner, session, views  # noqa: F401
from .campaign_builders import add_draft
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_read_never_records_activity_on_its_command_session(admin, google):  # noqa: F811
    """Passive admission: a read-only session reads, and nothing is renewed."""
    store = admin.service.store
    add_draft(store, store.active(), uuid4())
    secret = session(admin, scope="read-only")
    code, _ = one(admin, "history", "list", secret=secret)
    assert code == 0
    command = PortalSession.objects.get(
        pk__in=AutomationLogin.objects.values("portal_session_id")
    )
    # Inserted at version 1 and closed at exit (version 2); a renewal of
    # its activity would have made it 3.
    assert command.revoked_at is not None and command.version == 2


def test_heartbeat_never_revives_an_ended_command_session(admin, google):  # noqa: F811
    """A command session already revoked is not renewed."""
    store = admin.service.store
    add_draft(store, store.active(), uuid4())
    secret = session(admin)
    code, _ = one(admin, "history", "list", secret=secret)
    assert code == 0
    command = PortalSession.objects.get(
        pk__in=AutomationLogin.objects.values("portal_session_id")
    )
    assert command.revoked_at is not None
    assert automation.heartbeat(command) is False


def test_an_ended_session_is_exit_5_for_every_read(admin, google):  # noqa: F811
    """Revoked between commands: each read refuses before reading."""
    secret = session(admin)
    row = AutomationSession.objects.get()
    actor = current_principal(admin.service.store, row.principal_id)
    automation.revoke(row.pk, actor, reason="revoked_by_owner")
    for argv in (("history", "list"),):
        code, document = one(admin, *argv, secret=secret)
        assert code == 5 and document["error"]["code"] == "session_ended", argv


def test_an_unknown_secret_reads_nothing(admin, google):  # noqa: F811
    """No session, no read."""
    code, document = one(admin, "history", "list", secret=secrets.token_urlsafe(32))
    assert code == 5 and document["error"]["code"] == "session_missing"
    assert UUID(document["correlation_id"])


def test_a_read_during_a_restore_review_is_unavailable(admin, google):  # noqa: F811
    """A restore under review withholds the read: exit 3, retry later."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    from .auth_builders import unguarded

    store = admin.service.store
    add_draft(store, store.active(), uuid4())
    secret = session(admin)
    with unguarded():
        SystemConfiguration.objects.update(restore_review_required=True)
    for argv in (("report", "participation"),):
        code, document = one(admin, *argv, secret=secret)
        assert code == 3 and document["error"]["code"] == "unavailable", argv
