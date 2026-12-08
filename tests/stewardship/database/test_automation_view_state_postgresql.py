"""An automation session's view state across its invocations (#2779).

The admin-automation spec's "Django session reuse": what one invocation's
views leave in its command session carries to the next invocation of the
same automation session, kept in one ``django_session`` row whose key only
that session's secret names. Proven here against PostgreSQL: the state
carries; the admission keys are never read from it; it is isolated from
other automation sessions and from browsers; it is written on the web's
own restricted login; and it is deleted at logout, when the session is
found ended, and by the maintenance task once it lapses.
"""

import threading
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.test import Client

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts import automation_view_state as view_state
from parishkit.stewardship.accounts.admin_session_store import SessionStore, digest
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.sessions import cleanup_anonymous_sessions
from parishkit.stewardship.deployment import ServiceRole

from .auth_builders import signed_in, unguarded
from .automation_builders import command, paired, two_admins  # noqa: F401
from .test_automation_sessions_postgresql import owner
from .test_background_grants_postgresql import task_login

pytestmark = pytest.mark.django_db(transaction=True)


def stored(secret):
    """The ``django_session`` row holding ``secret``'s view state, or None."""
    return Session.objects.filter(
        session_key=digest(view_state.view_state_key(secret))
    ).first()


def run(service, secret, **values):
    """One invocation: admit, let a view set ``values``, keep, close.

    Returns the command's caller. The values are saved to the command
    session as the session middleware saves a request's change.
    """
    caller = command(service, secret)
    for name, value in values.items():
        caller.session[name] = value
    caller.session.save()
    view_state.keep(secret, caller.session, caller.automation_session)
    automation.close_command_session(caller.portal_session)
    return caller


def plant(secret, data, *, expires=None):
    """Write ``data`` as ``secret``'s view state directly, as a forger would."""
    store = SessionStore(view_state.view_state_key(secret))
    Session.objects.update_or_create(
        session_key=store.stored_key,
        defaults={
            "session_data": store.encode(data),
            "expire_date": expires or automation.database_now() + timedelta(hours=1),
        },
    )


def test_view_state_carries_to_the_next_invocation(auth_service, google):
    """A value one invocation's view left is in the next one's session; a
    value removed is gone; nothing left deletes the row."""
    _, secret, row = paired(auth_service)
    first = run(auth_service, secret, go_live_check={"verified": True})
    second = command(auth_service, secret)
    assert second.session["go_live_check"] == {"verified": True}
    # A new command session each time, never the earlier one's.
    assert second.portal_session.pk != first.portal_session.pk
    assert second.session.session_key != first.session.session_key
    del second.session["go_live_check"]
    second.session.save()
    view_state.keep(secret, second.session, second.automation_session)
    automation.close_command_session(second.portal_session)
    assert stored(secret) is None
    assert "go_live_check" not in command(auth_service, secret).session


def test_only_saved_view_state_carries(auth_service, google):
    """A change the command session never saved (a failed request's) is not
    kept, as a browser's session would not hold it."""
    _, secret, _ = paired(auth_service)
    caller = command(auth_service, secret)
    caller.session["unsaved"] = 1
    view_state.keep(secret, caller.session, caller.automation_session)
    assert stored(secret) is None


def test_admission_never_reads_its_keys_from_the_carried_state(auth_service, google):
    """Planted admission keys are ignored: the scope, marker, principal,
    recovery epoch and fingerprint are admission's own, and the session is
    admitted as the read-only session it is."""
    _, secret, row = paired(auth_service, scope="read-only")
    other = uuid4()
    plant(
        secret,
        {
            "principal": str(other),
            "automation_session": str(other),
            "automation_scope": "full",
            "recovery_epoch": "forged",
            "authority_fingerprint": "forged",
            "_session_expiry": 10**9,
            "kept": "yes",
        },
    )
    caller = command(auth_service, secret)
    assert caller.scope == "read_only" and caller.read_only
    session = caller.session
    assert session["automation_session"] == str(row.pk)
    assert session["automation_scope"] == "read_only"
    assert session["principal"] == str(row.principal_id)
    assert session["recovery_epoch"] != "forged"
    assert session["authority_fingerprint"] != "forged"
    assert session["kept"] == "yes"
    assert session.get_expiry_date() <= caller.portal_session.expires_at
    # Keeping it again drops every admission key.
    caller.session.save()
    view_state.keep(secret, caller.session, caller.automation_session)
    kept = SessionStore(view_state.view_state_key(secret)).load()
    assert kept == {"kept": "yes"}


def test_the_state_is_isolated_from_other_sessions_and_browsers(
    two_admins,  # noqa: F811
    google,
):
    """Another automation session, even the same Administrator's, sees none
    of it; a browser cannot open the row as an Admin or Family session; no
    session row names it."""
    _, first_secret, _ = paired(two_admins)
    _, second_secret, _ = paired(two_admins)
    run(two_admins, first_secret, mine="first")
    assert "mine" not in command(two_admins, second_secret).session
    row = stored(first_secret)
    assert row is not None
    assert not PortalSession.objects.filter(session_id=row.session_key).exists()
    # The stored digest presented as the Admin cookie opens nothing (the
    # store looks up its digest), and the row is left as it was.
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = row.session_key
    assert browser.get("/admin/session/status").status_code == 401
    # A signed-in browser's own session never holds it.
    browser, _ = signed_in()
    key = browser.cookies["pk_admin"].value
    assert "mine" not in SessionStore(key).load()
    assert stored(first_secret).session_data == row.session_data


def test_the_web_login_keeps_and_reads_the_state(auth_service, google):
    """The command runs on the web's restricted login: its grants suffice."""
    _, secret, _ = paired(auth_service)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run(auth_service, secret, step="one")
        assert command(auth_service, secret).session["step"] == "one"


def test_the_state_expires_twelve_hours_on_never_after_the_deadline(
    auth_service, google
):
    """Each write sets the row's expiry to twelve hours later, capped by the
    automation session's deadline."""
    _, secret, row = paired(auth_service, days=1)
    before = automation.database_now()
    run(auth_service, secret, step="one")
    expiry = stored(secret).expire_date
    assert before + timedelta(hours=12) <= expiry <= row.expires_at
    with unguarded():
        type(row).objects.filter(pk=row.pk).update(
            expires_at=automation.database_now() + timedelta(hours=1)
        )
    run(auth_service, secret, step="two")
    row.refresh_from_db()
    assert stored(secret).expire_date == row.expires_at


def test_logout_deletes_the_state(auth_service, google):
    """``logout`` deletes it in the ending's own transaction."""
    _, secret, row = paired(auth_service)
    run(auth_service, secret, step="one")
    caller = command(auth_service, secret)
    result = admin_cli.logout(
        None, SimpleNamespace(secret=secret), None, {"caller": caller}
    )
    assert result["ended"] is True
    assert stored(secret) is None


def test_an_ended_session_never_keeps_and_its_state_is_deleted(auth_service, google):
    """An invocation that ends after a revocation deletes the state instead
    of writing it; one refused as ended deletes what is left."""
    _, secret, row = paired(auth_service)
    run(auth_service, secret, step="one")
    caller = command(auth_service, secret)
    caller.session["step"] = "two"
    caller.session.save()
    assert automation.revoke(row.pk, owner(auth_service), reason="revoked_by_owner")
    view_state.keep(secret, caller.session, caller.automation_session)
    assert stored(secret) is None
    plant(secret, {"step": "three"})
    with pytest.raises(automation.SessionUnusable) as refused:
        command(auth_service, secret)
    assert refused.value.code == "session_ended"
    assert stored(secret) is None


def test_the_maintenance_task_deletes_lapsed_state(auth_service, google):
    """Once expired, the anonymous-session cleanup deletes the row, which no
    session names; a live row stays."""
    _, secret, _ = paired(auth_service)
    _, other_secret, _ = paired(auth_service)
    run(auth_service, secret, step="one")
    run(auth_service, other_secret, step="one")
    with unguarded():
        Session.objects.filter(pk=stored(secret).pk).update(
            expire_date=automation.database_now() - timedelta(seconds=1)
        )
    assert view_state.load(secret) == {}
    cleanup_anonymous_sessions()
    assert stored(secret) is None
    assert stored(other_secret) is not None


def test_a_write_waiting_on_logout_never_brings_the_state_back(auth_service, google):
    """A final write that waits on logout's lock of the session row reads
    liveness after the lock, so it sees the ending and deletes rather than
    re-creating the state logout deleted."""
    _, secret, _ = paired(auth_service)
    run(auth_service, secret, step="one")
    caller = command(auth_service, secret)
    caller.session["step"] = "two"
    caller.session.save()
    done, errors = threading.Event(), []

    def write():
        """The other invocation's final write, on its own connection."""
        try:
            view_state.keep(secret, caller.session, caller.automation_session)
        except Exception as error:  # noqa: BLE001 -- reported below.
            errors.append(error)
        finally:
            connection.close()
            done.set()

    thread = threading.Thread(target=write)
    with transaction.atomic():
        automation.end_session(
            caller.automation_session,
            reason="logout",
            actor_id=caller.principal.identity,
        )
        view_state.forget(secret)
        thread.start()
        # It waits on the session row this transaction locked.
        assert not done.wait(1)
    thread.join(30)
    assert done.is_set() and not errors, errors
    assert stored(secret) is None
