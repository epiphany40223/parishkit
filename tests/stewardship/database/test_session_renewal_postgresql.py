"""The shared Admin inactivity dialog's passive status and explicit renewal."""

# ruff: noqa: F811 -- pytest resolves the imported fixture dependencies.

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.db.models import F
from django.test import Client

from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.session_policy import ADMIN_IDLE
from parishkit.stewardship.accounts.setup_models import SetupAttempt
from parishkit.stewardship.audit.models import AuditEvent

from ..setup_samples import VALUES
from .auth_builders import signed_in, unguarded
from .campaign_builders import change
from .leader_builders import grant_role
from .role_grants import web_login
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_setup_views_postgresql import post, setup_http, started  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

STATUS = "/admin/session/status"
RENEW = "/admin/session/renew"


def backdate(delta):
    """Make the one Admin session look ``delta`` idle, as if time had passed.

    The session guard only lets sign-in and activity move forward, so the test
    briefly disables the table's triggers (as the test superuser, restoring any
    runtime login in use) and moves sign-in, activity and creation back
    together. The absolute limit stays put.
    """
    row = PortalSession.objects.get(revoked_at__isnull=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT session_user")
        (login,) = cursor.fetchone()
        cursor.execute("RESET SESSION AUTHORIZATION")
        with transaction.atomic():
            cursor.execute(
                "ALTER TABLE stewardship_portal_session DISABLE TRIGGER USER"
            )
            cursor.execute(
                "UPDATE stewardship_portal_session SET created_at=created_at-%s, "
                "authenticated_at=authenticated_at-%s, "
                "last_activity_at=last_activity_at-%s WHERE id=%s",
                [delta, delta, delta, row.pk],
            )
            cursor.execute("ALTER TABLE stewardship_portal_session ENABLE TRIGGER USER")
        cursor.execute("SELECT current_user")
        if cursor.fetchone()[0] != login:
            cursor.execute(f'SET SESSION AUTHORIZATION "{login}"')
    row.refresh_from_db()
    return row


def instant(value):
    """Parse one ISO instant from the JSON response."""
    return datetime.fromisoformat(value)


def test_status_is_passive_and_renewal_counts_as_activity(auth_service, google):
    """Reading deadlines renews nothing; the CSRF-checked POST renews idle only."""
    browser, _ = signed_in()
    row = backdate(timedelta(minutes=40))
    status = browser.get(STATUS)
    assert status.status_code == 200 and status["Cache-Control"] == "no-store"
    data = status.json()
    assert instant(data["idle_deadline"]) == row.last_activity_at + ADMIN_IDLE
    assert instant(data["absolute_deadline"]) == row.expires_at
    assert PortalSession.objects.get(pk=row.pk).last_activity_at == row.last_activity_at
    # Without the CSRF token the renewal is refused and nothing changes.
    assert browser.post(RENEW).status_code == 403
    assert PortalSession.objects.get(pk=row.pk).last_activity_at == row.last_activity_at
    renewed = post(browser, RENEW, {})
    assert renewed.status_code == 200, renewed.content
    after = PortalSession.objects.get(pk=row.pk)
    assert after.last_activity_at > row.last_activity_at
    assert after.expires_at == row.expires_at
    data = renewed.json()
    assert instant(data["idle_deadline"]) == after.last_activity_at + ADMIN_IDLE
    assert instant(data["absolute_deadline"]) == row.expires_at


def test_status_says_whose_session_it_is_and_keeps_old_forms_working(
    auth_service, google
):
    """An open page compares the user it was drawn for with the status, and
    takes its token: a new sign-in refuses the page's own (#4061)."""
    browser, _ = signed_in()
    page = browser.get("/admin/").content.decode()
    old = browser.get(STATUS).json()
    row = PortalSession.objects.get(revoked_at__isnull=True)
    assert old["user"] == str(row.principal_id)
    assert f'data-user="{old["user"]}"' in page
    signed_in(browser)  # a new sign-in from the same browser
    passive = {"HTTP_X_PARISHKIT_READ": "passive"}
    answer = browser.get(STATUS, **passive)
    new = answer.json()
    assert new["user"] == old["user"] and not answer.cookies
    refused = browser.post(RENEW, {"csrfmiddlewaretoken": old["csrf_token"]})
    assert refused.status_code == 403
    renewed = browser.post(RENEW, {"csrfmiddlewaretoken": new["csrf_token"]})
    assert renewed.status_code == 200


def test_renewal_never_extends_the_absolute_limit(auth_service, google):
    """Near the absolute limit, renewal reports that limit as the idle deadline."""
    browser, _ = signed_in()
    row = PortalSession.objects.get(revoked_at__isnull=True)
    # The deadline is immutable in SQL (#306); only the owner can seed it.
    with unguarded():
        PortalSession.objects.filter(pk=row.pk).update(
            expires_at=F("last_activity_at") + timedelta(minutes=3),
            version=F("version") + 1,
        )
    data = post(browser, RENEW, {}).json()
    after = PortalSession.objects.get(pk=row.pk)
    assert instant(data["absolute_deadline"]) == after.expires_at
    assert instant(data["idle_deadline"]) == after.expires_at


def test_idle_session_cannot_be_renewed(auth_service, google):
    """After the idle deadline, status reports signed out and renewal revokes."""
    browser, _ = signed_in()
    row = backdate(ADMIN_IDLE + timedelta(seconds=1))
    assert browser.get(STATUS).status_code == 401
    assert PortalSession.objects.get(pk=row.pk).revoked_at is None  # Passive.
    assert post(browser, RENEW, {}).status_code == 401
    assert PortalSession.objects.get(pk=row.pk).revoked_at is not None


def test_renewal_keeps_the_setup_attempt_alive(setup_http, google):
    """During setup the endpoints pass the gate, and setup idles out at 60 minutes."""
    with web_login():
        browser = started()
        # Forty-five minutes idle would have ended setup under the old limit.
        backdate(timedelta(minutes=45))
        assert browser.get(STATUS).status_code == 200
        renewed = post(browser, RENEW, {})
        assert renewed.status_code == 200, renewed.content
        backdate(timedelta(minutes=45))
        version = str(SetupAttempt.objects.get().version)
        saved = post(
            browser, "/admin/setup/parish", VALUES["parish"] | {"version": version}
        )
        assert saved.status_code == 302, saved.content
        assert SetupAttempt.objects.get().state == "collecting"


def test_status_reads_deadlines_after_a_role_change(auth_service, google, monkeypatch):
    """A changed role is not a signed-out session: status still answers (#755).

    The passive read neither rotates nor revokes the session and records no
    privilege change; the next ordinary request rotates it as usual.
    """
    from parishkit.stewardship.accounts import sessions

    browser, _ = signed_in()
    row = PortalSession.objects.get(revoked_at__isnull=True)
    monkeypatch.setattr(sessions, "_authority_fingerprint", lambda _: "changed")
    status = browser.get(STATUS)
    assert status.status_code == 200, status.content
    assert set(status.json()) == {
        "state",
        "user",
        "csrf_token",
        "server_now",
        "idle_deadline",
        "absolute_deadline",
    }
    assert instant(status.json()["absolute_deadline"]) == row.expires_at
    after = PortalSession.objects.get(pk=row.pk)
    assert after.revoked_at is None and after.version == row.version
    assert not AuditEvent.objects.filter(event_type="admin_privileges_changed")
    # The renewal is ordinary activity, so it rotates the session as before.
    assert post(browser, RENEW, {}).status_code == 200
    assert PortalSession.objects.get(pk=row.pk).revoked_at is not None
    assert AuditEvent.objects.filter(event_type="admin_privileges_changed").count() == 1


def test_stale_authority_is_only_for_read_only_checks():
    """Admitting stale authority while renewing activity is a programming error."""
    from parishkit.stewardship.accounts.sessions import authenticated_admin

    with pytest.raises(ValueError, match="read-only"):
        authenticated_admin(None, store=None, stale_authority=True)


READER = "reader@example.org"
COUNTS = "/admin/background/counts"
AUTOMATIC = {"HTTP_X_PARISHKIT_READ": "passive"}


def user(store, role):
    """Give the reader ``role`` in place of the one they had; None gives none."""
    records = store.active().document()["sections"]["login_rules"]
    held = next(row["id"] for row in records if row["values"]["email"] == READER)
    patch = [{"operation": "remove", "section": "login_rules", "id": held}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    if role is not None:
        grant_role(store, READER, role)


def reader(auth_service, google, role):
    """A second user, signed in as ``role``, and their one session row."""
    grant_role(auth_service.store, READER, role)
    google[0]["email"] = READER
    browser, _ = signed_in()
    return browser, PortalSession.objects.get(revoked_at__isnull=True)


def replacements():
    """How many sessions a change of roles or Ministries has replaced."""
    return AuditEvent.objects.filter(event_type="admin_privileges_changed").count()


@pytest.mark.parametrize(
    "before, after, status",
    [("administrator", "staff", 403), ("staff", "administrator", 200)],
)
def test_an_automatic_read_leaves_the_new_session_to_the_next_page(
    auth_service, google, before, after, status
):
    """After a change of roles an automatic read, whose answer the page may
    never take in, is held to the new roles but sends no new cookie: the old
    one works for the next page, which replaces it (#3991)."""
    browser, row = reader(auth_service, google, before)
    cookie = browser.cookies["pk_admin"].value
    assert browser.get(COUNTS).status_code == (200 if before != "staff" else 403)
    user(auth_service.store, after)
    counts = browser.get(COUNTS, **AUTOMATIC)
    assert counts.status_code == status
    assert (b"queued" in counts.content) is (status == 200)
    home = browser.get("/admin/", **AUTOMATIC)
    assert home.status_code == 200
    assert (COUNTS.encode() in home.content) is (status == 200)
    for answer in (counts, home):
        assert not {"pk_admin", "pk_admin_csrf"} & set(answer.cookies)
    kept = PortalSession.objects.get(pk=row.pk)
    assert (kept.revoked_at, kept.version) == (None, row.version)
    assert replacements() == 0
    # The next page a person opens replaces the session at once, as before.
    page = browser.get("/admin/")
    assert page.status_code == 200 and page.cookies["pk_admin"].value != cookie
    assert PortalSession.objects.get(pk=row.pk).revoked_at is not None
    assert replacements() == 1
    # The mark never brings the old cookie back.
    stale = Client()
    stale.cookies["pk_admin"] = cookie
    assert stale.get(COUNTS, **AUTOMATIC).status_code == 403
    assert browser.get("/admin/", **AUTOMATIC).status_code == 200


def test_the_automatic_mark_on_a_post_changes_nothing(auth_service, google):
    """A POST is always a person's: marked or not, it replaces the session."""
    browser, row = reader(auth_service, google, "administrator")
    user(auth_service.store, "staff")
    token = browser.cookies["pk_admin_csrf"].value
    answer = browser.post(RENEW, {"csrfmiddlewaretoken": token}, **AUTOMATIC)
    assert answer.status_code == 200 and "pk_admin" in answer.cookies
    assert PortalSession.objects.get(pk=row.pk).revoked_at is not None


def test_an_automatic_read_ends_a_removed_users_session_at_once(auth_service, google):
    """With no role left, the first automatic read is refused and ends the
    session, as any request does."""
    browser, row = reader(auth_service, google, "administrator")
    user(auth_service.store, None)
    answer = browser.get(COUNTS, **AUTOMATIC)
    assert answer.status_code == 403 and b"queued" not in answer.content
    assert PortalSession.objects.get(pk=row.pk).revoked_at is not None
    assert AuditEvent.objects.filter(event_type="admin_revoked").count() == 1
