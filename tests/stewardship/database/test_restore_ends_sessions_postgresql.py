"""A restore ends every sign-in the backup held (#3727).

``restore-begin`` runs as the admin-recovery login while web is stopped. In
the transaction that opens the review it ends the restored Admin sessions,
and the transition it records is what ends each restored Family session and
pending Google sign-in. Emailed Family codes and links are never touched
(#537): the same code and link sign a Family in again after the release.
"""

from uuid import uuid4

import pytest
from django.db import connection
from django.test import Client

from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    DeploymentCredentialState,
    FamilyAccessToken,
    FamilyAccessTokenGeneration,
    FamilyCampaign,
    FamilyCodeFingerprint,
    FamilySession,
)
from parishkit.stewardship.campaigns.restore_review import (
    begin_review,
    release_review,
)
from parishkit.stewardship.deployment import ServiceRole

from .auth_builders import signed_in, start
from .credential_builders import family_link
from .response_builders import login
from .task_logins import task_login, web_login
from .test_restore_review_postgresql import as_web, list_held_emails_for

pytestmark = pytest.mark.django_db(transaction=True)

SESSIONS = "/admin/users/sessions/"
REVIEW = "/admin/maintenance"


def restore(backup_at):
    """Run ``restore-begin``'s work as the operator's admin-recovery login."""
    with task_login(ServiceRole.ADMIN_RECOVERY, exact=True):
        return begin_review(
            backup_at=backup_at, reason="restore", correlation_id=uuid4()
        )


def release():
    """Find the held emails, then release the site, as the web login."""
    as_web(list_held_emails_for)
    as_web(
        release_review,
        request_id=uuid4(),
        expected_runtime_version=SystemConfiguration.objects.get().version,
    )


def credentials():
    """Every column of every row that holds or binds a Family code or link."""
    return {
        model.__name__: list(model.objects.order_by("pk").values())
        for model in (
            FamilyAccessToken,
            FamilyAccessTokenGeneration,
            FamilyCodeFingerprint,
            CampaignCredentialState,
            DeploymentCredentialState,
        )
    }


def callback(browser, query):
    """Return from Google to finish the sign-in ``start`` began."""
    return browser.get(
        "/admin/oauth/callback", {"code": "synthetic-code", "state": query["state"][0]}
    )


def ended(row):
    """How many times the audit records this Admin session's ending."""
    return AuditEvent.objects.filter(
        event_type="admin_revoked", actor_id=row.principal_id, subject_id=row.pk
    ).count()


def test_restored_admin_sessions_are_dead(live_response_service, google):
    """Each is revoked and audited once; a new sign-in reaches the review."""
    first, _ = signed_in()
    second, _ = signed_in()
    rows = list(PortalSession.objects.filter(revoked_at__isnull=True))
    assert len(rows) == 2
    for browser in (first, second):
        assert browser.get(SESSIONS).status_code == 200
    review = restore(database_now())
    assert not PortalSession.objects.filter(revoked_at__isnull=True).exists()
    assert [ended(row) for row in rows] == [1, 1]
    # The ending is part of the transaction that opened the review.
    assert set(
        AuditEvent.objects.filter(event_type="admin_revoked").values_list(
            "correlation_id", flat=True
        )
    ) == {review.transition.correlation_id}
    for browser in (first, second):
        # The access gate's shared signed-out refusal.
        assert browser.get(REVIEW).status_code == 403
    again, response = signed_in(first)
    assert response.status_code == 302
    assert again.get(REVIEW).status_code == 200


def test_a_failed_restore_begin_ends_no_session(
    live_response_service, google, monkeypatch
):
    """The review and the endings commit together or not at all."""
    from parishkit.stewardship.accounts import sessions

    genuine = sessions.end_restored_admin_sessions

    def failing(**values):
        """End the sessions, then fail before the transaction commits."""
        genuine(**values)
        raise RuntimeError("stopped")

    monkeypatch.setattr(sessions, "end_restored_admin_sessions", failing)
    signed_in()
    with pytest.raises(RuntimeError, match="stopped"):
        restore(database_now())
    assert not SystemConfiguration.objects.get().restore_review_required
    assert PortalSession.objects.filter(revoked_at__isnull=True).count() == 1


def test_a_restored_pending_sign_in_is_dead(live_response_service, google):
    """A sign-in begun before the backup cannot finish; a new one can."""
    browser = Client(enforce_csrf_checks=True)
    query = start(browser)
    # A sign-in's start is kept in whole seconds, and one started in the
    # restore's own second counts as new, so let that second pass.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(1.1)")
    restore(database_now())
    # As the real web login, which must be able to read the restore's time.
    with web_login():
        assert callback(browser, query).status_code == 403
    assert not PortalSession.objects.exists()
    with web_login():
        assert callback(browser, start(browser)).status_code == 302
    assert PortalSession.objects.filter(revoked_at__isnull=True).count() == 1


def test_a_restored_family_session_is_dead_and_its_code_and_link_are_not(
    live_response_service, google
):
    """The old session never works again; the emailed code and link still do."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    link = family_link(harness.rings, family)
    row = FamilySession.objects.get(revoked_at__isnull=True)
    assert harness.client.get("/family/").status_code == 200
    before = credentials()
    restore(database_now())
    assert credentials() == before
    signed_in()
    release()
    assert credentials() == before
    # First presented after the release, so the restore alone ended it.
    row.refresh_from_db()
    assert row.revoked_at is None
    # As the real web login, which must be able to read the restore's time.
    with web_login():
        refused = harness.client.get("/family/")
    assert (refused.status_code, refused["Location"]) == (302, "/")
    row.refresh_from_db()
    assert row.revoked_at is not None
    assert (
        AuditEvent.objects.filter(
            event_type="family_session_ended", subject_id=row.pk
        ).count()
        == 1
    )
    with web_login():
        by_code, response = login(harness.code)
        assert response.status_code == 302
        assert by_code.get("/family/").status_code == 200
        by_link = Client(enforce_csrf_checks=True)
        assert by_link.get("/access/" + link)["Location"] == "/family/"
        assert by_link.get("/family/").status_code == 200


def test_running_it_again_ends_nothing_new(live_response_service, google):
    """A re-run for the open review keeps the session signed in since, and a
    sign-in started since can still finish."""
    backup_at = database_now()
    signed_in()
    restore(backup_at)
    browser, _ = signed_in()
    pending = Client(enforce_csrf_checks=True)
    query = start(pending)
    before = credentials()
    events = AuditEvent.objects.count()
    again = restore(backup_at)
    assert not again.started
    assert AuditEvent.objects.count() == events
    assert credentials() == before
    assert PortalSession.objects.filter(revoked_at__isnull=True).count() == 1
    assert browser.get(REVIEW).status_code == 200
    assert callback(pending, query).status_code == 302
