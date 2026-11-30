"""Administrator session lifetime: 60 minutes idle, 12 hours absolute."""

import pytest

from parishkit.sync.accounts import sessions

pytestmark = pytest.mark.django_db

PASSIVE = {"HTTP_X_PARISHKIT_READ": "passive"}


@pytest.fixture
def clock(monkeypatch, signed_in):
    """A controllable clock, started at the signed-in session's sign-in time."""

    class Clock:
        at = signed_in.session[sessions.SIGNED_IN_AT]

        def advance(self, **delta):
            from datetime import timedelta

            self.at += timedelta(**delta).total_seconds()

    clock = Clock()
    monkeypatch.setattr(sessions, "now", lambda: clock.at)
    return clock


def active_at(client):
    """The session's recorded activity time."""
    return client.session[sessions.ACTIVE_AT]


def test_idle_expiry(signed_in, clock):
    """Sixty minutes without the administrator acting ends the session."""
    clock.advance(minutes=59)
    assert signed_in.get("/runs/").status_code == 200
    clock.advance(minutes=60)
    response = signed_in.get("/runs/")
    assert response.status_code == 302
    assert response["Location"].startswith("/sign-in/")


def test_absolute_expiry(signed_in, clock):
    """Twelve hours after sign-in the session ends, however active."""
    for _ in range(12):
        clock.advance(minutes=59)
        assert signed_in.get("/runs/").status_code == 200
    clock.advance(minutes=59)
    assert signed_in.get("/runs/").status_code == 302


def test_normal_request_renews(signed_in, clock):
    """A page the administrator opens renews the idle deadline."""
    clock.advance(minutes=30)
    signed_in.get("/runs/")
    assert active_at(signed_in) == clock.at
    clock.advance(minutes=45)
    assert signed_in.get("/runs/").status_code == 200


def test_renewal_writes_at_most_once_a_minute(signed_in, clock):
    """Back-to-back requests do not each rewrite the session."""
    clock.advance(minutes=5)
    signed_in.get("/runs/")
    first = active_at(signed_in)
    clock.advance(seconds=30)
    signed_in.get("/runs/")
    assert active_at(signed_in) == first


def test_poll_does_not_renew(signed_in, clock):
    """A passive refresh is served but leaves the idle deadline alone."""
    before = active_at(signed_in)
    clock.advance(minutes=30)
    assert signed_in.get("/runs/", **PASSIVE).status_code == 200
    assert active_at(signed_in) == before
    clock.advance(minutes=31)
    response = signed_in.get("/runs/", **PASSIVE)
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"


def test_expired_poll_gets_401_not_a_redirect(client):
    """With no session at all, a passive refresh gets 401 JSON (UI-S-003)."""
    response = client.get("/runs/", **PASSIVE)
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"


def test_passive_header_on_a_post_still_renews(signed_in, clock):
    """Only GET and HEAD can be passive; a POST is always the person acting."""
    clock.advance(minutes=30)
    signed_in.post("/account/appearance/", {"appearance": "dark"}, **PASSIVE)
    assert active_at(signed_in) == clock.at


def test_public_pages_ignore_the_header(client):
    """Health and sign-in stay public for passive requests."""
    assert client.get("/health", **PASSIVE).status_code == 200
    assert client.get("/sign-in/", **PASSIVE).status_code == 200


def test_session_without_clocks_is_expired(client, django_user_model):
    """A session not started by sign-in (no timestamps) is not honoured."""
    from parishkit.sync.accounts.models import AllowlistEntry

    user = django_user_model.objects.create(username="u")
    AllowlistEntry.objects.create(
        address="a@example.org", issuer="i", subject="s", user=user
    )
    client.force_login(
        user, backend="parishkit.sync.accounts.backends.AllowlistBackend"
    )
    assert client.get("/runs/").status_code == 302


def test_limits_match_stewardship_admin():
    """60 minutes idle and 12 hours absolute (Administrator decision)."""
    assert sessions.IDLE.total_seconds() == 3600
    assert sessions.ABSOLUTE.total_seconds() == 12 * 3600


# --- a session-exempt view: the setup pages' passive state read ---------------


def stored(client):
    """The stored session row behind ``client``'s cookie, or ``None``."""
    from django.conf import settings
    from django.contrib.sessions.models import Session

    key = client.cookies[settings.SESSION_COOKIE_NAME].value
    return Session.objects.filter(session_key=key).first()


def touched_session(response):
    """Whether serving ``response`` read the session or set its cookie.

    Django's session middleware adds ``Vary: Cookie`` whenever anything
    read the session, and sets (or clears) the cookie when it changed.
    """
    from django.conf import settings

    return (
        "Cookie" in response.get("Vary", "")
        or settings.SESSION_COOKIE_NAME in response.cookies
    )


def test_setup_state_answers_anonymously_without_a_session(client):
    """Anyone may read it, and it creates no session."""
    for headers in ({}, PASSIVE):
        response = client.get("/setup/state", **headers)
        assert response.status_code == 200
        assert response.json()["setup_finished"] is True
        assert not touched_session(response)


def test_setup_state_never_renews_a_signed_in_session(signed_in, clock):
    """Even an ordinary (not passive) read leaves the administrator's idle
    deadline and the stored session's expiry as they were."""
    before = (active_at(signed_in), stored(signed_in).expire_date)
    clock.advance(minutes=30)
    for headers in ({}, PASSIVE):
        response = signed_in.get("/setup/state", **headers)
        assert response.status_code == 200
        assert not touched_session(response)
    assert (active_at(signed_in), stored(signed_in).expire_date) == before
    # The same read on an ordinary page renews: the exemption is the cause.
    signed_in.get("/runs/")
    assert active_at(signed_in) == clock.at


def test_setup_state_never_ends_an_expired_session(signed_in, clock):
    """An expired session is not ended (deleted) by the read, and no new
    session is created in its place."""
    key = signed_in.session.session_key
    clock.advance(minutes=61)
    response = signed_in.get("/setup/state", **PASSIVE)
    assert response.status_code == 200
    assert not touched_session(response)
    assert stored(signed_in) is not None
    assert signed_in.session.session_key == key
    assert "_auth_user_id" in signed_in.session


def test_setup_state_keeps_a_setup_claim_in_an_expired_session(signed_in, clock):
    """A host recovery code claimed in a browser whose administrator
    session has since expired: the read leaves the claim in place."""
    from parishkit.sync.setup import tokens
    from parishkit.sync.setup.models import IDENTITY

    response = signed_in.post("/setup/", {"code": tokens.issue(IDENTITY)})
    assert response.status_code == 302
    assert tokens.CLAIM in signed_in.session
    clock.advance(minutes=61)
    assert signed_in.get("/setup/state", **PASSIVE).status_code == 200
    assert tokens.CLAIM in signed_in.session
