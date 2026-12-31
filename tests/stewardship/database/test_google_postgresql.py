"""Google cryptographic claims, durable sessions, early limits and namespace tests."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.sessions.models import Session
from django.db import connections
from django.db.models import F
from django.test import Client
from requests import ReadTimeout

from parishkit.stewardship.accounts import google_places
from parishkit.stewardship.accounts.models import PortalSession, PortalUser
from parishkit.stewardship.accounts.sessions import cleanup_admin_sessions
from parishkit.stewardship.audit.models import AuditEvent

from ..google_refusals import KEY_REFUSED, answer_tokens, error_body
from ..policy_factory import address
from .auth_builders import OMIT, auth_runtime, signed_in, start, unguarded

pytestmark = pytest.mark.django_db(transaction=True)


def test_full_google_flow_uses_pkce_nonce_signed_claims_and_no_password_user(
    auth_service, google
):
    """Authentication exchanges state for a new DB session without provider tokens."""
    from allauth.socialaccount.models import SocialAccount, SocialToken
    from django.contrib.auth.models import User

    client = Client(enforce_csrf_checks=True)
    query = start(client)
    before = client.cookies["pk_admin"].value
    assert query["code_challenge_method"] == ["S256"]
    assert len(query["nonce"][0]) >= 32
    assert len(query["scope"]) == 1
    assert set(query["scope"][0].split()) == {"openid", "email"}
    # Google ignores max_age and auth_time requests, so none is sent (#1547).
    assert "max_age" not in query and "claims" not in query
    assert query["prompt"] == ["select_account"]
    response = client.get(
        "/admin/oauth/callback", {"code": "synthetic", "state": query["state"][0]}
    )
    assert response.status_code == 302
    assert response["Location"] == "/admin/"
    assert google[1][0] and len(google[1][0]) >= 43
    assert client.cookies["pk_admin"].value != before
    assert client.cookies["pk_admin"]["path"] == "/admin/"
    assert client.cookies["pk_admin"]["httponly"]
    assert "pk_family" not in client.cookies
    assert not User.objects.exists()
    assert not SocialAccount.objects.exists()
    assert not SocialToken.objects.exists()
    row = PortalSession.objects.get()
    assert row.expires_at - row.last_activity_at == timedelta(hours=12)
    assert PortalUser.objects.get().google_subject == "synthetic-google-subject"
    assert client.get("/admin/").status_code == 200
    data = Session.objects.get(pk=row.session_id).get_decoded()
    assert set(data) == {
        "principal",
        "recovery_epoch",
        "authority_fingerprint",
        "_session_expiry",
    }
    assert AuditEvent.objects.filter(event_type="admin_login").count() == 1


@pytest.mark.parametrize(
    "claims",
    [
        {"email_verified": False},
        {"nonce": "wrong"},
        {"nonce": "é"},
        {"aud": "different"},
        {"iss": "https://attacker.example"},
        {"exp": 1},
        {"sub": ""},
        {"email": "broken"},
        {"auth_time": None},
        {"auth_time": True},
        {"auth_time": "123"},
        {"auth_time": 0},
        {"auth_time": 10**30},
    ],
)
def test_signed_but_invalid_claims_do_not_issue_session(auth_service, google, claims):
    """Even a trusted signature cannot compensate for wrong OIDC claim values."""
    google[0].update(claims)
    client, response = signed_in()
    assert response.status_code == 403
    assert not PortalSession.objects.exists()
    assert b"synthetic" not in response.content
    assert "/admin/login" in response.content.decode()


def test_sign_in_records_signed_authentication_not_callback_time(auth_service, google):
    """An older signed instant is retained; a new callback cannot reset its age."""
    from parishkit.stewardship.accounts.sessions import database_now

    instant = int(database_now().timestamp()) - 20
    google[0]["auth_time"] = instant
    _, response = signed_in()
    assert response.status_code == 302
    assert PortalSession.objects.get().authenticated_at.timestamp() == instant


@pytest.mark.parametrize("age", [301, 86400])
def test_an_old_google_sign_in_admits_privileged_actions(auth_service, google, age):
    """An existing Google session of any age signs in and admits actions (#1547).

    The action records the signed Google instant, not the callback time.
    """
    from django.test import RequestFactory

    from parishkit.stewardship.accounts.sessions import database_now, sign_in_instant

    instant = int(database_now().timestamp()) - age
    google[0]["auth_time"] = instant
    browser, response = signed_in()
    assert response.status_code == 302
    row = PortalSession.objects.get()
    assert row.authenticated_at.timestamp() == instant
    assert row.expires_at - row.last_activity_at == timedelta(hours=12)
    assert browser.get("/admin/").status_code == 200
    request = RequestFactory().get("/admin/")
    request.portal_session = row
    assert sign_in_instant(request) == row.authenticated_at


def test_missing_auth_time_uses_the_nonce_bound_issue_time(auth_service, google):
    """Google never sends auth_time; the sign-in records the token's issue time."""
    from django.test import RequestFactory

    from parishkit.stewardship.accounts.sessions import sign_in_instant

    google[0]["auth_time"] = OMIT
    _, response = signed_in()
    assert response.status_code == 302
    row = PortalSession.objects.get()
    request = RequestFactory().get("/admin/")
    request.portal_session = row
    assert sign_in_instant(request) == row.authenticated_at


def test_future_google_authentication_is_denied(auth_service, google):
    """Provider clock skew cannot manufacture future privileged authority."""
    from parishkit.stewardship.accounts.sessions import database_now

    google[0]["auth_time"] = int(database_now().timestamp()) + 60
    _, response = signed_in()
    assert response.status_code == 403


@pytest.mark.parametrize(
    "issued,expires,status",
    [(20, 3620, 302), (-3630, -30, 302), (300, 3900, 403), (-3900, -300, 403)],
)
def test_a_clock_a_little_off_still_signs_in(
    auth_service, google, issued, expires, status
):
    """#4066: a minute's difference from Google's clock is tolerated; more is
    refused with its own reason, and however often, locks nobody out."""
    from parishkit.stewardship.accounts.sessions import database_now

    now = int(database_now().timestamp())
    google[0].update(iat=now + issued, exp=now + expires, auth_time=OMIT)
    # One failed callback would already lock this network out.
    limiter = auth_service.limiter
    limiter.limits = replace(limiter.limits, admin_callbacks=1)
    for _ in range(1 if status == 302 else 2):
        _, response = signed_in()
        assert response.status_code == status
    assert PortalSession.objects.count() == (status == 302)
    if status == 302:
        assert PortalSession.objects.get().authenticated_at <= database_now()
        return
    assert b"date and time on this site's server" in response.content
    assert AuditEvent.objects.filter(event_type="admin_login_denied").count() == 1
    # The clock is right again: the same network signs in at once.
    google[0].update(iat=now, exp=now + 3600)
    assert signed_in()[1].status_code == 302


def test_google_callback_configuration_gap_is_retryable(
    auth_service, google, monkeypatch
):
    """A file/SQL activation mismatch returns the sealed retry page, not a 500."""
    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts import authentication

    def unavailable(*args):
        raise ConfigError("Synthetic configuration activation gap")

    monkeypatch.setattr(authentication, "current_principal", unavailable)
    _, response = signed_in()
    assert response.status_code == 503
    assert response["Retry-After"] == "5"
    assert not PortalSession.objects.exists()


def test_missing_policy_epoch_returns_retryable_denial(
    auth_service, google, monkeypatch
):
    """A pre-bootstrap callback cannot construct an invalid identity counter."""
    from parishkit.stewardship.accounts import authentication

    class EmptyEpochs:
        """Model an absent bootstrap epoch without deleting immutable SQL history."""

        def order_by(self, *args):
            return self

        def values_list(self, *args, **kwargs):
            return self

        def first(self):
            return None

    monkeypatch.setattr(authentication.PolicyEpoch, "objects", EmptyEpochs())
    _, response = signed_in()
    assert response.status_code == 503
    assert not PortalSession.objects.exists()


def test_signed_denied_account_is_not_authorized(auth_service, google):
    """A verified personal identity has no implicit parish role."""
    google[0]["email"] = "outsider@example.net"
    _, response = signed_in()
    assert response.status_code == 403
    assert not PortalSession.objects.exists()


NO_ACCESS = "You signed in with Google as <strong>{}</strong>, but that address"


def test_a_refused_account_is_told_its_verified_address(auth_service, google):
    """Google verified the address, so its page names it (#2116).

    The address is in this response's body only, never its headers or
    cookies, and the page's "Sign in with a different account" form starts
    an ordinary sign-in that asks Google for its account chooser.
    """
    import re
    from html import unescape
    from urllib.parse import parse_qs, urlsplit

    google[0].update(email="outsider@example.net", sub="outsider-subject")
    client, response = signed_in()
    assert response.status_code == 403
    body = response.content.decode()
    assert "<h1>No access with this account</h1>" in body
    assert NO_ACCESS.format("outsider@example.net") in body
    assert "Need access? Ask the parish staff member" in body
    assert "Tell them the address above." in body
    assert "Sign in with the email address the parish gave access to" not in body
    assert "Sign-in is unavailable" not in body
    assert '<a href="/">Family campaign portal</a>' in body
    assert "outsider" not in str(response.cookies)
    assert not any("outsider" in value for _, value in response.items())
    # The form posts to the sign-in route with a working CSRF token.
    form = re.search(
        r'<form method="post" action="/admin/login" autocomplete="off">.*?</form>',
        body,
        re.S,
    ).group(0)
    assert "Sign in with a different account" in unescape(form)
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', form)
    again = client.post("/admin/login", {"csrfmiddlewaretoken": token.group(1)})
    assert again.status_code == 302
    query = parse_qs(urlsplit(again["Location"]).query)
    assert query["prompt"] == ["select_account"]
    assert "outsider" not in again["Location"]


def test_a_disabled_user_reads_the_same_as_one_never_added(auth_service, google):
    """Never added and removed share one message that says neither (#2116)."""
    signed_in()
    PortalUser.objects.update(disabled=True, version=F("version") + 1)
    disabled = signed_in()[1].content.decode()
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    never = signed_in()[1].content.decode()
    assert NO_ACCESS.format("admin@example.org") in disabled
    assert NO_ACCESS.format("outsider@example.net") in never

    def shape(body, address):
        """The page with its address and CSRF token taken out."""
        import re

        body = body.replace(address, "ADDRESS")
        return re.sub(r'value="[^"]+"', 'value=""', body)

    assert shape(disabled, "admin@example.org") == shape(never, "outsider@example.net")


def test_a_replayed_sign_in_reads_as_unfinished(auth_service, google):
    """A used OAuth state says the sign-in didn't finish, naming no one."""
    client = Client(enforce_csrf_checks=True)
    query = start(client)
    data = {"code": "synthetic", "state": query["state"][0]}
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    assert client.get("/admin/oauth/callback", data).status_code == 403
    response = client.get("/admin/oauth/callback", data)
    assert response.status_code == 403
    body = response.content.decode()
    assert "<h1>Sign-in didn't finish</h1>" in body
    assert "outsider" not in body
    assert '<a href="/admin/login">Try signing in again</a>' in body


def test_the_sign_in_card_and_its_refusals_name_the_parish(auth_service, google):
    """#3153: the sign-in page and its refusals show the same parish name
    (and logo, when saved) at the top of the card, above the heading, from
    the same branding read; a refusal, drawn without the request, takes the
    request's own lookup. Nothing about the refused person is in it."""
    import re
    from html import escape

    from parishkit.stewardship.accounts.configuration_installation import (
        coherent_configuration,
    )

    def brand(body):
        """The card's brand paragraphs, and whether the first is above h1."""
        found = re.findall(r'<p class="brand">.*?</p>', body, re.S)
        return found, bool(found) and body.index(found[0]) < body.index("<h1")

    page = Client().get("/admin/login").content.decode()
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    refused = signed_in()[1].content.decode()
    data = {"code": "synthetic", "state": "invented"}
    unfinished = Client().get("/admin/oauth/callback", data).content.decode()
    assert "<h1>Sign-in didn't finish</h1>" in unfinished
    name = coherent_configuration(auth_service.store).active_configuration.parish.name
    (shown, above) = brand(page)
    assert above and len(shown) == 1 and escape(name) in shown[0]
    assert brand(refused) == brand(unfinished) == (shown, True)
    assert "outsider" not in shown[0]


def refusals():
    """Each named refusal's actor address, oldest first (#953)."""
    return [
        PortalUser.objects.get(pk=event.actor_id).email
        for event in AuditEvent.objects.filter(
            event_type="admin_login_refused"
        ).order_by("created_at", "id")
    ]


def test_refused_account_is_named_once_per_window(auth_service, google, monkeypatch):
    """A verified account policy refuses is named, bounded per account (#953).

    It replaces the anonymous sample, carries no context, and a second
    account gets its own entry inside the first one's window.
    """
    from parishkit.stewardship.accounts import auth_incidents
    from parishkit.stewardship.audit.models import AuditContext

    google[0].update(email="outsider@example.net", sub="outsider-subject")
    assert signed_in()[1].status_code == 403
    assert signed_in()[1].status_code == 403
    assert refusals() == ["outsider@example.net"]
    refused = AuditEvent.objects.get(event_type="admin_login_refused")
    assert refused.subject_id is None
    assert not AuditContext.objects.filter(event=refused).exists()
    assert not AuditEvent.objects.filter(event_type="admin_login_denied").exists()
    google[0].update(email="stranger@example.net", sub="stranger-subject")
    assert signed_in()[1].status_code == 403
    assert refusals() == ["outsider@example.net", "stranger@example.net"]
    # Once the window has passed, the same account is named again.
    monkeypatch.setattr(auth_incidents, "ACCOUNT_REFUSAL_INTERVAL", timedelta(0))
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    assert signed_in()[1].status_code == 403
    assert refusals() == [
        "outsider@example.net",
        "stranger@example.net",
        "outsider@example.net",
    ]
    assert not PortalSession.objects.exists()


def test_disabled_identity_is_a_named_refusal(auth_service, google):
    """A disabled identity with an Administrator rule is refused and named."""
    signed_in()
    PortalUser.objects.update(disabled=True, version=F("version") + 1)
    assert signed_in()[1].status_code == 403
    assert refusals() == ["admin@example.org"]


def test_concurrent_refusals_of_one_account_write_one_entry(auth_service, google):
    """Two refusals of one account racing on separate connections name it once.

    The deployment-wide advisory lock serializes the check and the insert, so
    exactly one of the two writes the entry (#968).
    """
    from parishkit.stewardship.accounts.auth_incidents import record_account_refusal

    signed_in()
    user_id = PortalUser.objects.get().pk
    barrier = Barrier(2)

    def refuse():
        """Start together, then refuse the same account on a new connection."""
        try:
            barrier.wait(10)
            return record_account_refusal(user_id)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=20) for f in [pool.submit(refuse) for _ in "ab"]]
    assert sorted(results) == [False, True]
    assert refusals() == ["admin@example.org"]


def test_concurrent_refusals_of_two_accounts_respect_the_ceiling(
    auth_service, google, monkeypatch
):
    """Two different accounts racing at the ceiling's edge write one entry.

    Their per-account checks never conflict, so only the deployment-wide
    advisory lock stops both from passing the ceiling check; the loser
    falls back to the anonymous sample (#968).
    """
    from parishkit.stewardship.accounts import auth_incidents
    from parishkit.stewardship.accounts.sessions import database_now

    monkeypatch.setattr(auth_incidents, "ACCOUNT_REFUSAL_CEILING", 1)
    users = [
        PortalUser.objects.create(
            google_subject=f"{name}-subject",
            email=f"{name}@example.net",
            verified_at=database_now(),
        ).pk
        for name in ("one", "two")
    ]
    barrier = Barrier(2)

    def refuse(user_id):
        """Start together, then refuse one account on a new connection."""
        try:
            barrier.wait(10)
            return auth_incidents.record_account_refusal(user_id)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            f.result(timeout=20) for f in [pool.submit(refuse, u) for u in users]
        ]
    assert sorted(results) == [False, True]
    assert len(refusals()) == 1
    assert AuditEvent.objects.filter(event_type="admin_login_denied").count() == 1


def test_refusal_lock_wait_is_a_bounded_retryable_outage(auth_service, google):
    """A refusal that cannot get the refusal lock within its one-second
    timeout is the retryable 503, not a hung sign-in (#968). The limit is
    read where the wait begins, and the 503 shows that it ended the wait: the
    holder keeps the lock until the answer is here. No clock is involved, so
    a slow machine passes too."""
    import psycopg

    settings = connections["default"].settings_dict
    holder = psycopg.connect(
        host=settings["HOST"],
        port=settings["PORT"],
        dbname=settings["NAME"],
        user=settings["USER"],
        password=settings["PASSWORD"],
        autocommit=True,
    )
    limits = []

    def limited(execute, sql, params, many, context):
        """Read the limit in force before the wait for the refusal lock; without
        one the wait would never end, so fail instead."""
        if "pg_advisory_xact_lock" in sql and params == [736228, 4]:
            cursor = context["cursor"].cursor
            limits.append(cursor.execute("SHOW lock_timeout").fetchone()[0])
            assert limits == ["1s"]
        return execute(sql, params, many, context)

    try:
        holder.execute("SELECT pg_advisory_lock(736228, 4)")
        google[0].update(email="outsider@example.net", sub="outsider-subject")
        with connections["default"].execute_wrapper(limited):
            _, response = signed_in()
    finally:
        holder.execute("SELECT pg_advisory_unlock(736228, 4)")
        holder.close()
    assert response.status_code == 503
    assert limits == ["1s"]
    assert not refusals()
    assert not PortalSession.objects.exists()


def test_refusals_past_the_ceiling_become_anonymous_samples(
    auth_service, google, monkeypatch
):
    """Cheap Google accounts cannot flood the log: past the deployment-wide
    ceiling a refusal falls back to the anonymous sample (#968)."""
    from parishkit.stewardship.accounts import auth_incidents

    monkeypatch.setattr(auth_incidents, "ACCOUNT_REFUSAL_CEILING", 2)
    for name in ("one", "two", "three", "four"):
        google[0].update(email=f"{name}@example.net", sub=f"{name}-subject")
        assert signed_in()[1].status_code == 403
    assert refusals() == ["one@example.net", "two@example.net"]
    # The sample keeps its own five-minute bound and names no one.
    denied = AuditEvent.objects.get(event_type="admin_login_denied")
    assert denied.actor_id is None


def test_refusal_audit_outage_is_retryable_after_counting(
    auth_service, google, monkeypatch
):
    """A database failure naming a refusal is the retryable 503, and the
    limiter has already counted the attempt (#968)."""
    from django.db import DatabaseError

    from parishkit.stewardship.accounts import auth_incidents, authentication

    class Broken:
        """An audit table whose every read fails as an outage would."""

        class objects:  # noqa: N801 - mirrors the model manager attribute
            @staticmethod
            def filter(**kwargs):
                raise DatabaseError("Synthetic audit outage")

    counted = []
    record_failure = authentication.record_failure

    def counting(*args, **kwargs):
        """Note that the limiter accounting ran, then run it."""
        counted.append(kwargs["identity"])
        return record_failure(*args, **kwargs)

    monkeypatch.setattr(authentication, "record_failure", counting)
    monkeypatch.setattr(auth_incidents, "AuditEvent", Broken)
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    _, response = signed_in()
    assert response.status_code == 503
    assert not PortalSession.objects.exists()
    assert len(counted) == 1 and counted[0]


def test_identity_limited_attempt_stays_an_anonymous_sample(
    auth_service, google, monkeypatch
):
    """An attempt the per-identity limiter stops before policy runs names no
    one, even for an account policy would refuse (#968)."""
    limiter = auth_service.limiter
    checked = limiter.counters

    def limited(counters, *, failure=False):
        """Report the identity window as exhausted; count everything else."""
        if not failure and counters[0].name.startswith("admin_identity_"):
            return 30
        return checked(counters, failure=failure)

    monkeypatch.setattr(limiter, "counters", limited)
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    response = signed_in()[1]
    assert response.status_code == 429
    # The page names no one, and says the account's own window (#4011).
    assert (
        b"Too many sign-in attempts. Wait fifteen minutes, then try again."
        in response.content
    )
    assert b"outsider" not in response.content
    assert not refusals()
    assert AuditEvent.objects.get(event_type="admin_login_denied").actor_id is None


def test_anonymous_refusal_stays_a_sample_with_no_actor(auth_service, google):
    """A state replayed elsewhere names no one: the sampled record (#953)."""
    client = Client(enforce_csrf_checks=True)
    query = start(client)
    data = {"code": "synthetic", "state": query["state"][0]}
    assert client.get("/admin/oauth/callback", data).status_code == 302
    assert Client().get("/admin/oauth/callback", data).status_code == 403
    denied = AuditEvent.objects.get(event_type="admin_login_denied")
    assert denied.actor_id is None
    assert not refusals()


def test_google_state_is_one_use_and_unknown_state_never_calls_provider(
    auth_service, google
):
    """Retrying a callback cannot replay a consumed provider state."""
    client = Client(enforce_csrf_checks=True)
    query = start(client)
    data = {"code": "synthetic", "state": query["state"][0]}
    assert client.get("/admin/oauth/callback", data).status_code == 302
    # Still signed in, so the second try only opens Home (#4021).
    assert client.get("/admin/oauth/callback", data)["Location"] == STILL
    assert Client().get("/admin/oauth/callback", data).status_code == 403
    assert len(google[1]) == 1


# Where a second choice opens the portal: Home, asked to name the person (#4024).
STILL = "/admin/?signin=unchanged"


def choose_again(client, state, **extra):
    """Go Back to Google's list and choose: the used state with a new code."""
    data = {"code": "another", "state": state, "next": "/admin/users", **extra}
    return client.get("/admin/oauth/callback", data)


def counted(limiter):
    """How often this address, and the whole deployment, counted a failure."""
    keys = (
        limit_key(limiter, "window:admin_callback"),
        f"{limiter.namespace}:aggregate:admin:attempts",
    )
    return [limiter.client.zcard(key) for key in keys]


def session_rows():
    """Everything the database holds of every Admin session."""
    return list(PortalSession.objects.order_by("pk").values()), list(
        Session.objects.order_by("pk").values()
    )


@pytest.mark.parametrize("state", ["used", "invented", None])
def test_a_signed_in_browser_choosing_again_opens_home(auth_service, google, state):
    """#4021: a signed-in browser's unknown state opens Home and counts nothing,
    even more often than the limit. The session is neither replaced nor renewed,
    whoever prepared the link, and nothing of the request picks the address."""
    limiter = auth_service.limiter
    client = Client(enforce_csrf_checks=True)
    used = start(client)["state"][0]
    assert choose_again(client, used).status_code == 302
    cookie, before = client.cookies["pk_admin"].value, session_rows()
    audited = AuditEvent.objects.count()
    # Another account is chosen this time; nobody can know, nothing changes.
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    sent = {"used": used, "invented": "invented", None: ""}[state]
    for _ in range(limiter.limits.admin_callbacks + 2):
        again = choose_again(client, sent)
        assert (again.status_code, again["Location"]) == (302, STILL)
        assert not again.cookies
    assert client.cookies["pk_admin"].value == cookie
    assert session_rows() == before
    assert AuditEvent.objects.count() == audited
    assert len(google[1]) == 1
    assert counted(limiter) == [0, 0]
    # Cancelling at Google the second time is no different.
    assert choose_again(client, sent, error="access_denied")["Location"] == STILL
    # The bucket still holds a signed-in browser, and a closed network too.
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    seen = {choose_again(client, sent).status_code for _ in range(40)}
    assert seen == {302, 429}
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    for _ in range(limiter.limits.admin_callbacks):
        choose_again(Client(), "invented")
    assert choose_again(client, sent).status_code == 429


@pytest.mark.parametrize("changed", ["roles", "Ministries"])
def test_a_session_whose_access_changed_still_opens_home(
    auth_service, google, monkeypatch, changed
):
    """#4021: a changed role is no sign-out; Home, not the callback, applies it."""
    from parishkit.stewardship.accounts import sessions
    from parishkit.stewardship.accounts.policy import Principal

    client = Client(enforce_csrf_checks=True)
    used = start(client)["state"][0]
    assert choose_again(client, used).status_code == 302
    roles = {"staff"} if changed == "roles" else {"administrator"}
    now = Principal(
        PortalSession.objects.get().principal_id,
        frozenset(roles),
        frozenset({7} if changed == "Ministries" else ()),
    )
    monkeypatch.setattr(sessions, "current_principal", lambda *args: now)
    before = session_rows()
    again = choose_again(client, used)
    assert (again.status_code, again["Location"]) == (302, STILL)
    assert not again.cookies and session_rows() == before
    assert counted(auth_service.limiter) == [0, 0]


def still_named(body):
    """The name the notice gives, or None without it (#4024)."""
    import re
    from html import unescape

    title = r'id="still-signed-in-title">You are still signed in as ([^<]+)</p>'
    found = re.findall(title, body)
    assert len(found) == body.count("data-still-signed-in>") <= 1
    return unescape(found[0]) if found else None


@pytest.mark.parametrize(
    "roles,heading",
    [
        (("administrator",), "Home"),
        (("staff",), "My review work"),
        (("ministry_leader",), "My review work"),
    ],
)
def test_the_page_a_second_choice_opens_names_the_session(
    auth_service, google, roles, heading
):
    """#4024: every role's own first page says whose session it is and offers
    Sign out; the same page at its own address doesn't."""
    from .test_role_refusal_postgresql import signed_in_with

    first = "first.person@example.org"
    client = signed_in_with(auth_service, google, first, roles)
    google[0].update(email="second@example.org", sub="second-subject")
    opened = choose_again(client, "used")["Location"]
    assert opened == STILL and "first" not in opened
    body = client.get(opened).content.decode()
    assert f">{heading}</h1>" in body
    assert still_named(body) == first
    assert f'<span class="account-name">{first}</span>' in body
    notice = body.split("data-still-signed-in>")[1].split("</aside>")[0]
    assert "To use another account, sign out first." in notice
    assert 'method="post" action="/admin/logout"' in notice
    assert "data-signout-confirm" not in notice and "second@" not in body
    assert still_named(client.get("/admin/").content.decode()) is None
    # Any other query is no notice.
    for other in ("signin=other", "signin=unchanged&name=Somebody"):
        assert still_named(client.get(f"/admin/?{other}").content.decode()) is None


def test_signing_out_of_the_named_session_lets_the_second_person_in(
    auth_service, google
):
    """#4024: the notice's advice ends where the second person wanted to be."""
    from .test_role_refusal_postgresql import signed_in_with

    client = signed_in_with(auth_service, google, "first@example.org", ("staff",))
    # The second person has access too, and is the one Google names from here.
    signed_in_with(auth_service, google, "second@example.org", ("staff",))
    opened = choose_again(client, "used")["Location"]
    assert still_named(client.get(opened).content.decode()) == "first@example.org"
    token = client.cookies["pk_admin_csrf"].value
    left = client.post("/admin/logout", {"csrfmiddlewaretoken": token})
    assert left["Location"] == "/admin/login"
    home = signed_in(client)[1]["Location"]
    body = client.get(home).content.decode()
    assert '<span class="account-name">second@example.org</span>' in body
    assert still_named(body) is None


def test_the_notice_never_outlives_the_session(auth_service, google):
    """#4024: a session that ended before the page opens leads to the sign-in
    page, and the new session's first page says nothing of "still"."""
    from parishkit.stewardship.accounts import sessions

    client, _ = signed_in()
    opened = choose_again(client, "used")["Location"]
    PortalSession.objects.update(
        revoked_at=sessions.database_now(), version=F("version") + 1
    )
    ended = client.get(opened)
    assert ended["Location"] == "/admin/login?ended=1"
    # Nor when a prepared sign-in link asks for that address.
    assert signed_in(Client(), next=STILL)[1]["Location"] == "/admin/"


def waited(client, state, seconds):
    """Let ``state`` have waited at Google for ``seconds``, as its browser's own
    stored session records it."""
    from parishkit.stewardship.accounts.admin_session_store import SessionStore

    session = SessionStore(session_key=client.cookies["pk_admin"].value)
    session["socialaccount_states"][state][1] -= seconds
    session.modified = True
    session.save()


def unfinished(response):
    """Whether the answer is the plain "Sign-in didn't finish" page."""
    return (
        response.status_code == 403
        and b"<h1>Sign-in didn't finish</h1>" in response.content
    )


@pytest.mark.parametrize("extra", [{}, {"error": "access_denied"}])
def test_an_own_sign_in_that_waited_too_long_is_no_failure(auth_service, google, extra):
    """#4025: refused as before, but uncounted, and used up: Back and choosing
    again is the same page. Google is never asked, and a new sign-in works."""
    limiter = auth_service.limiter
    client = Client(enforce_csrf_checks=True)
    late = start(client)["state"][0]
    waited(client, late, 601)
    for _ in range(limiter.limits.admin_callbacks + 2):
        assert unfinished(choose_again(client, late, **extra))
    assert counted(limiter) == [0, 0]
    assert not google[1] and not PortalSession.objects.exists()
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    assert signed_in(client)[1].status_code == 302


def test_a_sign_in_within_its_ten_minutes_goes_on(auth_service, google):
    """#4025: only one that is too old is refused early."""
    client = Client(enforce_csrf_checks=True)
    state = start(client)["state"][0]
    waited(client, state, 590)
    assert choose_again(client, state)["Location"] == "/admin/"
    assert len(google[1]) == 1


@pytest.mark.parametrize("sender", ["another browser", "ended", "cleared"])
def test_a_late_sign_in_nobody_can_place_counts_as_before(auth_service, google, sender):
    """#4025: only the session that holds the state proves who started it. One
    from elsewhere, or whose session ended or cleared it, is a failure."""
    limiter = auth_service.limiter
    client = Client(enforce_csrf_checks=True)
    late = start(client)["state"][0]
    waited(client, late, 601)
    if sender == "another browser":
        # One with a waiting sign-in of its own, which stays usable.
        client = Client(enforce_csrf_checks=True)
        own = start(client)["state"][0]
    elif sender == "ended":
        from parishkit.stewardship.accounts.sessions import database_now

        Session.objects.update(expire_date=database_now())
    else:
        own = start(client)["state"][0]
    assert unfinished(choose_again(client, late))
    assert counted(limiter) == [1, 1]
    if sender != "ended":
        assert choose_again(client, own)["Location"] == "/admin/"


def test_a_late_sign_in_is_late_first_after_a_recovery(
    auth_service, google, monkeypatch
):
    """#4025: one from before an offline recovery is refused either way; age is
    looked at first, so only the one that isn't too old counts."""
    from parishkit.stewardship.accounts import authentication

    client = Client(enforce_csrf_checks=True)
    late, fresh = (start(client)["state"][0] for _ in range(2))
    waited(client, late, 601)
    monkeypatch.setattr(authentication, "revocation_epoch", lambda: "later")
    assert unfinished(choose_again(client, late))
    assert counted(auth_service.limiter) == [0, 0]
    assert unfinished(choose_again(client, fresh))
    assert counted(auth_service.limiter) == [1, 1]
    assert not google[1] and not PortalSession.objects.exists()


def test_late_sign_ins_stay_behind_every_limit(auth_service, google):
    """#4025: each uncounted one took a counted start, the limit per minute
    holds, and a network that reached its ten gets none through."""
    limiter = auth_service.limiter
    client = Client(enforce_csrf_checks=True)
    late = [start(client)["state"][0] for _ in range(3)]
    starts = limit_key(limiter, "window:admin_start")
    assert limiter.client.zcard(starts) == 3
    for state in late:
        waited(client, state, 601)
    assert unfinished(choose_again(client, late[0]))
    # A used one is remembered only until the next; an older one counts.
    assert unfinished(choose_again(client, late[1]))
    assert counted(limiter) == [0, 0]
    assert unfinished(choose_again(client, late[0]))
    assert counted(limiter) == [1, 1]
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    seen = {choose_again(client, late[1]).status_code for _ in range(40)}
    assert seen == {403, 429}
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    for _ in range(limiter.limits.admin_callbacks):
        choose_again(Client(), "invented")
    assert choose_again(client, late[2]).status_code == 429


def test_a_signed_in_browsers_late_sign_in_keeps_the_session(auth_service, google):
    """#4025: a second sign-in that waited too long is refused, uncounted, and
    the person stays signed in; choosing again after that opens Home."""
    client, _ = signed_in()
    late = start(client)["state"][0]
    waited(client, late, 601)
    assert unfinished(choose_again(client, late))
    assert choose_again(client, late)["Location"] == STILL
    assert client.get("/admin/").status_code == 200
    assert PortalSession.objects.get().revoked_at is None
    assert counted(auth_service.limiter) == [0, 0] and len(google[1]) == 1


def test_the_second_of_two_tabs_opens_home(auth_service, google):
    """#4021: signing in in one tab ends the other's waiting sign-in, whose
    account is then never asked for: Home, uncounted, as the first account."""
    client = Client(enforce_csrf_checks=True)
    first, second = (start(client)["state"][0] for _ in range(2))
    assert choose_again(client, first).status_code == 302
    before = session_rows()
    assert choose_again(client, second)["Location"] == STILL
    assert session_rows() == before and len(google[1]) == 1
    assert counted(auth_service.limiter) == [0, 0]


@pytest.mark.parametrize(
    "ending", ["signed out", "idle", "expired", "recovery", "no role", "disabled"]
)
def test_an_ended_session_choosing_again_counts_as_before(
    auth_service, google, monkeypatch, ending
):
    """#4021: only a live session opens the portal; the check itself ends none.
    Changed roles, which alone are no sign-out, don't admit an ended one."""
    from parishkit.stewardship.accounts import sessions
    from parishkit.stewardship.accounts.policy import Principal

    client = Client(enforce_csrf_checks=True)
    used = start(client)["state"][0]
    assert choose_again(client, used).status_code == 302
    if ending != "disabled":
        roles = frozenset(() if ending == "no role" else {"staff"})
        now = Principal(PortalSession.objects.get().principal_id, roles)
        monkeypatch.setattr(sessions, "current_principal", lambda *args: now)
    if ending == "disabled":
        PortalUser.objects.update(disabled=True, version=F("version") + 1)
    elif ending == "recovery":
        monkeypatch.setattr(sessions, "revocation_epoch", lambda: "later")
    elif ending == "signed out":
        PortalSession.objects.update(
            revoked_at=sessions.database_now(), version=F("version") + 1
        )
    elif ending != "no role":
        row = PortalSession.objects.get()
        idle = row.last_activity_at + sessions.ADMIN_IDLE
        limit = idle if ending == "idle" else row.expires_at
        monkeypatch.setattr(sessions, "database_now", lambda: limit)
    before = session_rows()
    refused = choose_again(client, used)
    assert refused.status_code == 403
    assert b"<h1>Sign-in didn't finish</h1>" in refused.content
    assert session_rows() == before
    assert counted(auth_service.limiter) == [1, 1]


@pytest.mark.parametrize("first", ["no access", "cancelled"])
def test_choosing_again_after_no_sign_in_is_not_a_second_failure(
    auth_service, google, first
):
    """#4021: with nobody signed in, the browser that used the state up reads
    that the sign-in didn't finish, uncounted; any other state, or the same
    from another browser, counts, and no code reaches Google twice."""
    limiter = auth_service.limiter
    client = Client(enforce_csrf_checks=True)
    used = start(client)["state"][0]
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    extra = {"error": "access_denied"} if first == "cancelled" else {}
    assert choose_again(client, used, **extra).status_code == 403
    before, exchanges = counted(limiter), len(google[1])
    google[0].update(email="admin@example.org", sub="synthetic-google-subject")
    for _ in range(limiter.limits.admin_callbacks + 2):
        again = choose_again(client, used)
        assert again.status_code == 403
        assert b"<h1>Sign-in didn't finish</h1>" in again.content
        assert b"outsider" not in again.content
    assert counted(limiter) == before and before[0] == 0
    assert len(google[1]) == exchanges and not PortalSession.objects.exists()
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    assert choose_again(client, "invented").status_code == 403
    assert choose_again(Client(), used).status_code == 403
    assert counted(limiter) == [2, before[1] + 2]
    # The same browser then signs in as usual.
    assert signed_in(client)[1].status_code == 302


def test_a_signed_in_browser_still_changes_the_account(auth_service, google):
    """#4021: a sign-in that is waiting goes on; one whose account is refused
    leaves the session, and choosing again after that opens Home."""
    client, _ = signed_in()
    live = PortalSession.objects.get()
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    used = start(client)["state"][0]
    assert b"No access with this account" in choose_again(client, used).content
    assert choose_again(client, used)["Location"] == STILL
    live.refresh_from_db()
    assert live.revoked_at is None
    google[0].update(email="admin@example.org", sub="synthetic-second-subject")
    assert signed_in(client)[1].status_code == 302
    live.refresh_from_db()
    assert live.revoked_at is not None


def test_csrf_logout_clears_only_admin_and_ordered_cleanup_works(auth_service, google):
    """Logout revokes immediately; expiry cleanup cannot be blocked by PROTECT."""
    client, _ = signed_in()
    row = PortalSession.objects.get()
    client.cookies["pk_family"] = "independent-family-cookie"
    assert client.post("/admin/logout").status_code == 403
    for visit in (client.get, client.head):
        away = visit("/admin/logout?next=https://elsewhere.example/")
        assert away.status_code == 302
        assert away["Location"] == "/admin/login?signout=unfinished"
        assert away["Cache-Control"] == "no-store" and not away.cookies
    page = client.get("/admin/login?signout=unfinished").content.decode()
    assert "Signing out didn" in page and 'action="/admin/logout"' in page
    assert client.get("/admin/").status_code == 200
    row.refresh_from_db()
    assert row.revoked_at is None
    response = client.post(
        "/admin/logout", {"csrfmiddlewaretoken": client.cookies["pk_admin_csrf"].value}
    )
    assert response.status_code == 302
    row.refresh_from_db()
    assert row.revoked_at is not None
    assert client.cookies["pk_family"].value == "independent-family-cookie"
    assert response.cookies["pk_admin"]["max-age"] == 0
    assert cleanup_admin_sessions() == 1
    assert not PortalSession.objects.exists()
    assert not Session.objects.filter(pk=row.session_id).exists()
    assert (
        AuditEvent.objects.filter(event_type="admin_logout", subject_id=row.pk).count()
        == 1
    )


def test_deactivation_revokes_existing_session_next_request(auth_service, google):
    """Policy is loaded from current identity metadata, not roles in a cookie."""
    client, _ = signed_in()
    PortalUser.objects.update(disabled=True, version=F("version") + 1)
    response = client.get("/admin/")
    assert response.status_code == 302
    assert PortalSession.objects.get().revoked_at is not None


def test_missing_state_and_preverification_limit_are_accounted_once(
    auth_service, google
):
    """Rejected attempts still reach aggregate detection without contacting Google."""
    client = Client()
    for _ in range(12):
        response = client.get("/admin/oauth/callback", {"code": "sensitive"})
    assert response.status_code == 429
    assert 1 <= int(response["Retry-After"]) <= 3600
    assert not google[1]
    key = auth_service.limiter.namespace + ":aggregate:admin:attempts"
    assert auth_service.limiter.client.zcard(key) == 12


def test_a_full_room_is_not_locked_out_of_signing_in(auth_service, google):
    """#4011: callbacks that only the per-minute limit refused are no failures
    of their network, so the next one it admits signs in; real ones still are."""
    limiter = auth_service.limiter
    waiting = Client(enforce_csrf_checks=True)
    query = start(waiting)
    data = {"code": "synthetic", "state": query["state"][0]}
    bucket = f"{limiter.namespace}:bucket:admin:" + limiter.fingerprint(
        "ip", "127.0.0.1"
    )
    later = int(limiter.client.time()[0]) + 3600
    for _ in range(limiter.limits.admin_callbacks + 2):
        # Empty, however long the test takes: a later time has refilled nothing.
        limiter.client.hset(bucket, mapping={"tokens": 0, "at": later})
        refused = waiting.get("/admin/oauth/callback", data)
        assert refused.status_code == 429 and refused["Retry-After"] == "1"
        assert b"Sign-in is busy right now. Wait a few seconds" in refused.content
        assert b'<a href="">Try signing in again</a>' in refused.content
    assert not google[1]
    seen = limiter.client.zcard(limiter.namespace + ":aggregate:admin:attempts")
    assert seen == limiter.limits.admin_callbacks + 2
    assert not AuditEvent.objects.filter(event_type="admin_login_denied").exists()
    limiter.client.delete(bucket)
    # What the busy page's link does (#4017): the same sign-in, no other start.
    assert waiting.get("/admin/oauth/callback", data).status_code == 302
    assert limiter.client.zcard(limit_key(limiter, "window:admin_start")) == 1
    assert PortalSession.objects.count() == 1
    for _ in range(limiter.limits.admin_callbacks):
        blocked = Client().get("/admin/oauth/callback", {"code": "sensitive"})
    assert blocked.status_code == 429 and b"Wait ten minutes" in blocked.content
    assert len(google[1]) == 1


def limit_key(limiter, kind):
    """The Valkey key of one limit of the test client's own address."""
    return f"{limiter.namespace}:{kind}:" + limiter.fingerprint("ip", "127.0.0.1")


def test_twenty_wrong_first_choices_leave_sixty_sign_ins_within_the_limits(
    tmp_path, settings, real_limiter, google
):
    """#4017: behind one address, twenty accounts without access and then sixty
    sign-ins fit the default limits. One request at a time, and a busy one is
    repeated as it is: how a crowd behaves is not tried here."""
    leaders = [f"leader{n}@example.org" for n in range(60)]
    records = [address(), *(address(email, ("staff",)) for email in leaders)]
    auth_runtime(tmp_path, settings, real_limiter, records)
    valkey, bucket = real_limiter.client, limit_key(real_limiter, "bucket:admin")

    def patiently(ask):
        """Ask again after the busy page's second, which passes at once here."""
        while (response := ask()).status_code == 429:
            assert b"Sign-in is busy right now" in response.content
            valkey.hincrbyfloat(bucket, "at", -1)
        return response

    def choose(client, email):
        """Press the page's sign-in button and choose ``email`` at Google."""
        token = client.cookies["pk_admin_csrf"].value
        away = patiently(
            lambda: client.post("/admin/login", {"csrfmiddlewaretoken": token})
        )
        state = parse_qs(urlsplit(away["Location"]).query)["state"][0]
        google[0].update(email=email, sub=f"subject-{email}")
        data = {"code": "synthetic", "state": state}
        return patiently(lambda: client.get("/admin/oauth/callback", data))

    room = [Client(enforce_csrf_checks=True) for _ in leaders]
    for client in room:
        assert patiently(lambda c=client: c.get("/admin/login")).status_code == 200
    for n, client in enumerate(room[:20]):
        refused = choose(client, f"private{n}@example.net")
        assert refused.status_code == 403
        assert b"No access with this account" in refused.content
    for client, email in zip(room, leaders, strict=True):
        assert choose(client, email).status_code == 302
    assert PortalSession.objects.filter(revoked_at__isnull=True).count() == 60
    assert not valkey.exists(limit_key(real_limiter, "window:admin_callback"))


def test_only_a_verified_account_spares_its_network(auth_service, google):
    """#4017: whatever proves nothing still counts, and ten of those still
    shut the address, for a right account too."""
    limiter = auth_service.limiter
    failures = limit_key(limiter, "window:admin_callback")
    waiting = Client(enforce_csrf_checks=True)
    query = start(waiting)
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    assert signed_in()[1].status_code == 403
    assert limiter.client.zcard(failures) == 0
    google[0].update(email_verified=False)
    assert signed_in()[1].status_code == 403
    assert limiter.client.zcard(failures) == 1
    google[0].update(
        email="admin@example.org", sub="synthetic-google-subject", email_verified=True
    )
    forged = {"code": "sensitive", "state": "invented"}
    seen = [
        Client().get("/admin/oauth/callback", forged).status_code
        for _ in range(limiter.limits.admin_callbacks - 1)
    ]
    assert seen == [403] * (len(seen) - 1) + [429]
    exchanges = len(google[1])
    data = {"code": "synthetic", "state": query["state"][0]}
    blocked = waiting.get("/admin/oauth/callback", data)
    assert blocked.status_code == 429 and b"Wait ten minutes" in blocked.content
    assert len(google[1]) == exchanges
    assert not PortalSession.objects.exists()


def callback(limiter, **answer):
    """One new browser's sign-in, whose callback brings ``answer``."""
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    client = Client(enforce_csrf_checks=True)
    state = start(client)["state"][0]
    return client.get("/admin/oauth/callback", {"state": state, **answer})


@pytest.mark.parametrize(
    "answer", [(503, "<html>"), (429, ""), (200, ""), ReadTimeout("private")]
)
def test_googles_failure_does_not_lock_the_room_out(auth_service, monkeypatch, answer):
    """#4105: more tries than the network's limit, and it is still open. The
    limit of starts, which holds everybody, goes on counting."""
    limiter = auth_service.limiter
    asked = answer_tokens(monkeypatch, answer)
    tries = limiter.limits.admin_callbacks + 2
    for _ in range(tries):
        response = callback(limiter, code="synthetic")
        assert response.status_code == 403
        assert b"Try signing in again" in response.content
    assert len(asked) == tries and counted(limiter) == [0, 0]
    assert limiter.client.zcard(limit_key(limiter, "window:admin_start")) == tries
    assert not PortalSession.objects.exists()


def test_a_sign_in_without_a_place_at_google_can_start_again(auth_service, monkeypatch):
    """#4109: turned away before Google is asked, it counts nowhere and its
    state is used up; the same browser's next start reaches Google."""
    limiter = auth_service.limiter
    asked = answer_tokens(monkeypatch, (503, ""))
    monkeypatch.setattr(google_places, "WAIT_SECONDS", 0.01)
    monkeypatch.setattr(google_places, "_places", google_places.Places(1))
    client = Client(enforce_csrf_checks=True)
    query = {"code": "synthetic", "state": start(client)["state"][0]}
    with google_places.google_place():
        refused = client.get("/admin/oauth/callback", query)
    again = client.get("/admin/oauth/callback", query)
    for response in (refused, again):
        assert response.status_code == 403
        assert b"Try signing in again" in response.content
    assert asked == [] and counted(limiter) == [0, 0]
    query["state"] = start(client)["state"][0]
    client.get("/admin/oauth/callback", query)
    assert len(asked) == 1 and counted(limiter) == [0, 0]
    assert not PortalSession.objects.exists()


@pytest.mark.parametrize("query", [{"code": "made-up"}, {"error": "server_error"}])
def test_what_a_visitor_can_make_up_still_locks_the_network(
    auth_service, monkeypatch, query
):
    """#4105: a made-up code, or an error only claimed in the address, counts
    to ten; then nothing of that network reaches Google."""
    limiter = auth_service.limiter
    asked = answer_tokens(monkeypatch, (400, error_body("invalid_grant", KEY_REFUSED)))
    for _ in range(limiter.limits.admin_callbacks):
        response = callback(limiter, **query)
    assert counted(limiter) == [limiter.limits.admin_callbacks] * 2
    assert response.status_code == 429
    reached = len(asked)
    assert callback(limiter, code="synthetic").status_code == 429
    assert len(asked) == reached == (0 if "error" in query else 10)


def test_accounts_without_access_keep_their_own_limits(auth_service, google):
    """#4017: one account is held by its own limit, many by the limit on
    starts; neither shuts the network's callbacks."""
    limiter = auth_service.limiter
    limiter.limits = replace(limiter.limits, admin_starts=10)
    waiting = Client(enforce_csrf_checks=True)
    query = start(waiting)
    google[0].update(email="outsider@example.net", sub="outsider-subject")
    seen = []
    for _ in range(limiter.limits.admin_identity + 1):
        limiter.client.delete(limit_key(limiter, "bucket:admin"))
        response = signed_in()[1]
        seen.append(response.status_code)
    assert seen == [403] * 4 + [429] * 2
    assert b"Wait fifteen minutes" in response.content
    limiter.client.delete(limit_key(limiter, "bucket:admin"))
    for n in range(3):
        google[0].update(email=f"other{n}@example.net", sub=f"other{n}-subject")
        assert signed_in()[1].status_code == 403
    last = Client(enforce_csrf_checks=True)
    last.get("/admin/login")
    token = last.cookies["pk_admin_csrf"].value
    stopped = last.post("/admin/login", {"csrfmiddlewaretoken": token})
    assert stopped.status_code == 429 and b"Wait ten minutes" in stopped.content
    # Every one of them reached the detector of the whole deployment.
    assert limiter.client.zcard(f"{limiter.namespace}:aggregate:admin:attempts") == 9
    # Neither a refused account nor one over its own limit counted here.
    assert not limiter.client.exists(limit_key(limiter, "window:admin_callback"))
    google[0].update(email="admin@example.org", sub="synthetic-google-subject")
    data = {"code": "synthetic", "state": query["state"][0]}
    assert waiting.get("/admin/oauth/callback", data).status_code == 302


@pytest.mark.parametrize(
    "path",
    [
        "/accounts/login/",
        "/accounts/signup/",
        "/admin/password/",
        "/admin/recovery/",
        "/accounts/google/login/token/",
    ],
)
def test_password_signup_recovery_and_direct_token_routes_absent(auth_service, path):
    assert Client().get(path).status_code == 404


@pytest.mark.parametrize("absolute", [False, True])
def test_admin_idle_and_absolute_boundaries(
    auth_service, google, monkeypatch, absolute
):
    """A session ends at its idle or absolute limit and cleanup counts it."""
    from parishkit.stewardship.accounts import sessions

    browser, _ = signed_in()
    row = PortalSession.objects.get()
    if absolute:
        row.last_activity_at = row.expires_at - timedelta(minutes=5)
        # Future activity is refused by the session guard (#306); seed it.
        with unguarded():
            PortalSession.objects.filter(pk=row.pk).update(
                last_activity_at=row.last_activity_at,
                version=F("version") + 1,
            )
    boundary = (
        row.expires_at if absolute else row.last_activity_at + sessions.ADMIN_IDLE
    )
    monkeypatch.setattr(sessions, "database_now", lambda: boundary)
    assert browser.get("/admin/").status_code == 302
    row.refresh_from_db()
    assert row.revoked_at is not None
    assert sessions.cleanup_admin_sessions() == 1


def test_anonymous_cleanup_preserves_live_protected_sessions(auth_service, google):
    from django.contrib.sessions.backends.db import SessionStore
    from django.utils import timezone

    from parishkit.stewardship.accounts.auth_models import OAuthStateConsumption
    from parishkit.stewardship.accounts.sessions import cleanup_anonymous_sessions

    _, _ = signed_in()
    live = PortalSession.objects.get()
    expired = SessionStore()
    expired["oauth_state"] = "synthetic-state"
    expired.set_expiry(timezone.now() - timedelta(seconds=1))
    expired.save()
    OAuthStateConsumption.objects.create(
        fingerprint="a" * 64, expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert cleanup_anonymous_sessions() == (1, 1)
    assert Session.objects.filter(pk=live.session_id).exists()
    assert not Session.objects.filter(pk=expired.session_key).exists()


def test_changed_privileges_rotate_cookie_without_refreshing_authentication(
    auth_service, google, monkeypatch
):
    """A newly authorized scope cannot reuse the old session or its CSRF token."""
    from parishkit.stewardship.accounts import sessions
    from parishkit.stewardship.accounts.policy import Principal

    browser, _ = signed_in()
    original = PortalSession.objects.get()
    cookie = browser.cookies["pk_admin"].value
    csrf = browser.cookies["pk_admin_csrf"].value
    principal = Principal(original.principal_id, frozenset({"staff"}))
    monkeypatch.setattr(sessions, "current_principal", lambda *args: principal)
    assert browser.get("/admin/").status_code == 200
    assert browser.cookies["pk_admin"].value != cookie
    assert browser.cookies["pk_admin_csrf"].value != csrf
    replacement = PortalSession.objects.get(revoked_at__isnull=True)
    assert replacement.authenticated_at == original.authenticated_at
    assert replacement.expires_at == original.expires_at
    original.refresh_from_db()
    assert original.revoked_at is not None
    stale = Client()
    stale.cookies["pk_admin"] = cookie
    assert stale.get("/admin/").status_code == 302
    assert AuditEvent.objects.filter(event_type="admin_privileges_changed").count() == 1
    current_cookie = browser.cookies["pk_admin"].value
    assert browser.get("/admin/").status_code == 200
    assert browser.cookies["pk_admin"].value == current_cookie


def test_read_guard_never_rotates_privilege_transition(
    auth_service, google, monkeypatch
):
    """Streaming reauthorization fails closed if its prior admission became stale."""
    from django.test import RequestFactory

    from parishkit.stewardship.accounts import sessions
    from parishkit.stewardship.accounts.admin_session_store import SessionStore
    from parishkit.stewardship.accounts.policy import Principal

    browser, _ = signed_in()
    row = PortalSession.objects.get()
    principal = Principal(row.principal_id, frozenset({"staff"}))
    monkeypatch.setattr(sessions, "current_principal", lambda *args: principal)
    request = RequestFactory().get("/admin/")
    request.session = SessionStore(browser.cookies["pk_admin"].value)
    assert (
        sessions.authenticated_admin(request, store=auth_service.store, read_only=True)
        is None
    )
    assert PortalSession.objects.count() == 1
    row.refresh_from_db()
    assert row.revoked_at is None


def test_normal_admin_routing_does_not_repeat_session_authorization(
    auth_service, google, monkeypatch
):
    """The availability gate leaves normal expiry/rotation to the owning view."""
    from unittest.mock import Mock

    from parishkit.stewardship.accounts import sessions

    browser, _ = signed_in()
    checked = Mock(wraps=sessions.current_principal)
    monkeypatch.setattr(sessions, "current_principal", checked)
    version = PortalSession.objects.get().version
    assert browser.get("/admin/").status_code == 200
    # The dashboard has one ordinary admission and one post-query read guard.
    # The availability middleware and presentation context do neither again.
    assert checked.call_count == 2
    assert PortalSession.objects.get().version == version + 1


def test_signing_in_again_issues_a_new_session(auth_service, google):
    """The same Admin signing in again from the browser gets a new session.

    The old row is revoked as ``admin_reauthenticated``, the cookie changes,
    each sign-in is an ``admin_login`` and the sign-in returns home (#1547).
    """
    browser, _ = signed_in()
    original = PortalSession.objects.get()
    cookie = browser.cookies["pk_admin"].value
    _, response = signed_in(browser)
    assert response.status_code == 302
    assert response["Location"] == "/admin/"
    original.refresh_from_db()
    assert original.revoked_at is not None
    assert AuditEvent.objects.filter(
        event_type="admin_reauthenticated", subject_id=original.pk
    ).exists()
    row = PortalSession.objects.get(revoked_at__isnull=True)
    assert row.pk != original.pk and row.session_id != original.session_id
    assert row.principal_id == original.principal_id
    assert browser.cookies["pk_admin"].value != cookie
    assert AuditEvent.objects.filter(event_type="admin_login").count() == 2
    assert not AuditEvent.objects.filter(event_type="admin_step_up").exists()
    assert browser.get("/admin/").status_code == 200


def test_different_google_account_replaces_the_session(auth_service, google):
    """Another account from the same browser is a new login for that account."""
    browser, _ = signed_in()
    original = PortalSession.objects.get()
    cookie = browser.cookies["pk_admin"].value
    google[0]["sub"] = "synthetic-second-google-subject"
    _, response = signed_in(browser)
    assert response.status_code == 302
    original.refresh_from_db()
    assert original.revoked_at is not None
    replacement = PortalSession.objects.get(revoked_at__isnull=True)
    assert replacement.principal_id != original.principal_id
    assert browser.cookies["pk_admin"].value != cookie
    assert AuditEvent.objects.filter(event_type="admin_login").count() == 2
    assert not AuditEvent.objects.filter(event_type="admin_step_up").exists()


def test_idle_session_is_replaced_rather_than_revived(auth_service, google):
    """Signing in again cannot resurrect a session past its idle limit."""
    from parishkit.stewardship.accounts.sessions import database_now

    google[0]["auth_time"] = int(database_now().timestamp()) - 7200
    browser, _ = signed_in()
    original = PortalSession.objects.get()
    PortalSession.objects.filter(pk=original.pk).update(
        last_activity_at=original.authenticated_at + timedelta(minutes=1),
        version=F("version") + 1,
    )
    del google[0]["auth_time"]
    _, response = signed_in(browser)
    assert response.status_code == 302
    original.refresh_from_db()
    assert original.revoked_at is not None
    live = PortalSession.objects.get(revoked_at__isnull=True)
    assert live.pk != original.pk
    assert AuditEvent.objects.filter(event_type="admin_login").count() == 2
    # The idle session ends as a timeout, not as replaced by the sign-in.
    assert AuditEvent.objects.filter(
        event_type="admin_timeout", subject_id=original.pk
    ).exists()
    assert not AuditEvent.objects.filter(
        event_type="admin_reauthenticated", subject_id=original.pk
    ).exists()
    assert not AuditEvent.objects.filter(event_type="admin_step_up").exists()


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "/admin/"),
        ("/admin/integrations", "/admin/integrations"),
        ("/admin/users?page=2", "/admin/users?page=2"),
        ("/admin/setup/credentials/parishsoft", "/admin/setup/credentials/parishsoft"),
        ("/admin/login", "/admin/"),
        ("/admin/../family", "/admin/"),
        ("https://attacker.example/admin/", "/admin/"),
        ("//attacker.example/admin/", "/admin/"),
    ],
)
def test_sign_in_returns_only_to_a_checked_admin_page(
    auth_service, google, value, expected
):
    """A posted ``next`` is followed only when it is a same-origin Admin page.

    The sign-in page posts it after an ended session's page load (#2058);
    anything else, including an off-site address, lands on /admin/.
    """
    fields = {} if value is None else {"next": value}
    _, response = signed_in(**fields)
    assert response.status_code == 302
    assert response["Location"] == expected


def test_an_ended_session_signs_in_back_to_its_page(auth_service, google):
    """Ended session: page load -> sign-in with a notice -> back to the page.

    The whole #2058 path through real views: the shared admission refuses
    the ended session, the page load is redirected with the page as
    ``next``, the sign-in page shows its notice and carries ``next``, and
    the new session opens that page instead of the Admin home.
    """
    from urllib.parse import parse_qs, urlsplit

    from parishkit.stewardship.accounts.sessions import database_now

    page = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}
    client, _ = signed_in()
    PortalSession.objects.filter(revoked_at__isnull=True).update(
        revoked_at=database_now(), version=F("version") + 1
    )
    refused = client.get("/admin/users/?page=1", **page)
    assert refused.status_code == 302
    location = urlsplit(refused["Location"])
    query = parse_qs(location.query)
    assert (location.path, query) == (
        "/admin/login",
        {"ended": ["1"], "next": ["/admin/users/?page=1"]},
    )
    login = client.get(refused["Location"], **page)
    body = login.content.decode()
    assert login.status_code == 200
    assert "You were signed out" in body
    assert '<input type="hidden" name="next" value="/admin/users/?page=1">' in body
    assert "You were signed out" not in client.get("/admin/login").content.decode()
    _, response = signed_in(client, next=query["next"][0])
    assert (response.status_code, response["Location"]) == (
        302,
        "/admin/users/?page=1",
    )
