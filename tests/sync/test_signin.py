"""The whole sign-in flow through allauth, with a fake provider.

These pin the database-backed branches of the decision table (allowlist,
subject binding, provider errors) and what is audited for each.
"""

import html
import json
import logging
import time
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.providers.openid_connect.views import (
    OpenIDConnectOAuth2Adapter,
)
from django.contrib.auth import get_user_model

from parishkit.sync import notify
from parishkit.sync import secrets as secret_store
from parishkit.sync.accounts import signin
from parishkit.sync.accounts.backends import AllowlistBackend
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings

from .conftest import DISCOVERY
from .oidc import (
    CLIENT_ID,
    ENTRA_ISSUER,
    GOOGLE_ISSUER,
    OTHER_TENANT,
    TENANT,
    entra_claims,
    google_claims,
)

pytestmark = pytest.mark.django_db


def configure(kind="google"):
    """Configure the identity provider and its client secret."""
    IdentityProvider(
        kind=kind, client_id=CLIENT_ID, tenant_id=TENANT if kind == "entra" else ""
    ).save()
    secret_store.put(IdentityProvider.CLIENT_SECRET, "client-secret-value")
    CoreSettings.load().finish_setup()


def allow(address="admin@example.org", **fields):
    """Put an address on the allowlist."""
    return AllowlistEntry.objects.create(address=address, **fields)


def start(client, next_url="/runs/", **form):
    """POST the sign-in button; return the query sent to the IdP.

    ``form`` adds fields, such as ``reauth="1"`` for a step-up.
    """
    response = client.post("/sign-in/start/", {"next": next_url, **form})
    assert response.status_code == 302
    location = urlsplit(response["Location"])
    assert location.netloc == "idp.example"
    query = {k: v[0] for k, v in parse_qs(location.query).items()}
    return query


def finish(
    client, network, idp, claims, provider="google", state=None, form=None, extra=None
):
    """Run a whole sign-in whose ID token has ``claims`` (nonce filled in).

    ``form`` adds sign-in form fields (``reauth``); ``extra`` adds query
    parameters to the callback, as a forger could.
    """
    query = start(client, **(form or {}))
    claims = {**claims, "nonce": query["nonce"]} if "nonce" in claims else claims
    network.response = {"access_token": "access", "id_token": idp.token(claims)}
    return client.get(
        f"/sign-in/{provider}/callback/",
        {"code": "the-code", "state": state or query["state"], **(extra or {})},
    )


def last_audit():
    """The newest audit record."""
    return AuditRecord.objects.first()


def assert_logged_not_audited(caplog, reason):
    """An unverified refusal is logged with its reason and never audited."""
    assert not AuditRecord.objects.filter(outcome="refused").exists()
    assert f"sign-in refused before verification: {reason}" in caplog.text


# --- the redirect ---------------------------------------------------------


def test_start_sends_pkce_nonce_and_scopes(client, network):
    """The redirect carries state, a nonce, PKCE and only the needed scopes."""
    configure()
    query = start(client)
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == "http://testserver/sign-in/google/callback/"
    assert set(query["scope"].split()) == {"openid", "email"}
    assert query["code_challenge_method"] == "S256"
    assert len(query["nonce"]) >= 32 and query["state"]
    assert query["prompt"] == "select_account"


def test_start_for_entra_asks_for_the_upn(client, network):
    """Entra sign-in asks for the profile scope, which carries the UPN."""
    configure("entra")
    assert set(start(client)["scope"].split()) == {"openid", "profile", "email"}


def test_start_is_post_only(client, network):
    """A GET cannot start sign-in (no cross-site sign-in links)."""
    configure()
    assert client.get("/sign-in/start/").status_code == 405


def test_start_without_a_provider(client):
    """With no provider configured there is nothing to sign in with.

    (Before setup has finished every page says so instead; see
    ``test_setup.py``.)
    """
    assert client.post("/sign-in/start/").status_code == 403
    page = client.get("/sign-in/").content.decode()
    assert "not set up yet" in page


def test_sign_in_page_shows_the_provider(client, network):
    """The sign-in page names the configured provider and keeps next."""
    configure("entra")
    page = client.get("/sign-in/?next=/logs/").content.decode()
    assert "Sign in with Microsoft" in page
    assert 'value="/logs/"' in page


@pytest.mark.parametrize("unsafe", ["https://evil.example/", "//evil.example/", "x"])
def test_unsafe_next_falls_back_to_the_dashboard(unsafe):
    """Only paths on this site are followed after sign-in."""
    assert signin.safe_next(unsafe) == "/"


def test_no_socialapp_rows_are_used(network):
    """Apps come from IdentityProvider only; the secret stays in the seam."""
    configure()
    apps = signin.SyncSocialAccountAdapter().list_apps(None)
    assert [(a.provider, a.provider_id, a.pk) for a in apps] == [
        ("openid_connect", "google", None)
    ]
    assert apps[0].settings["fetch_userinfo"] is False


# --- admission ------------------------------------------------------------


def test_first_sign_in_binds_and_logs_in(client, network, idp):
    """The first sign-in records (issuer, subject) and starts a session."""
    configure()
    allow()
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 302
    assert response["Location"] == "/runs/"
    entry = AllowlistEntry.objects.get()
    assert (entry.issuer, entry.subject) == (GOOGLE_ISSUER, "google-subject-1")
    assert entry.bound_at is not None
    assert client.get("/runs/").status_code == 200
    record = last_audit()
    assert (record.action, record.actor, record.outcome) == (
        "sign_in",
        "admin@example.org",
        "ok",
    )


def test_bound_identity_signs_in_again(client, network, idp):
    """The same (issuer, subject) is admitted again, as the same user."""
    configure()
    allow()
    finish(client, network, idp, google_claims())
    user = AllowlistEntry.objects.get().user
    client.post("/sign-out/")
    assert client.get("/runs/").status_code == 302
    finish(client, network, idp, google_claims())
    assert AllowlistEntry.objects.get().user == user
    assert client.get("/runs/").status_code == 200


def test_entra_sign_in_matches_the_upn(client, network, idp):
    """Entra admits by UPN even when the email claim names someone else."""
    configure("entra")
    allow()
    claims = entra_claims(email="other@example.org")
    assert finish(client, network, idp, claims, "entra").status_code == 302
    assert AllowlistEntry.objects.get().issuer == ENTRA_ISSUER


def test_not_allowlisted(client, network, idp):
    """An address that is not on the allowlist is refused and audited."""
    configure()
    allow("someone@example.org")
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 403
    assert "can't sign in" in html.unescape(response.content.decode())
    assert last_audit().details == {
        "reason": "not_allowlisted",
        "issuer": GOOGLE_ISSUER,
        "subject": "google-subject-1",
    }
    assert client.get("/runs/").status_code == 302


def test_subject_mismatch_is_refused_audited_and_notified(client, network, idp, caplog):
    """The bound address with a different subject is refused and audited."""
    configure()
    allow(issuer=GOOGLE_ISSUER, subject="original-subject")
    with caplog.at_level(logging.WARNING, logger=notify.__name__):
        response = finish(client, network, idp, google_claims())
    assert response.status_code == 403
    assert last_audit().details == {
        "reason": "subject_mismatch",
        "issuer": GOOGLE_ISSUER,
        "subject": "google-subject-1",
    }
    assert "different account" in caplog.text
    entry = AllowlistEntry.objects.get()
    assert entry.subject == "original-subject"
    assert entry.user is None


def test_issuer_change_counts_as_a_mismatch(client, network, idp):
    """Switching providers does not silently rebind an entry."""
    configure("entra")
    allow(issuer=GOOGLE_ISSUER, subject="entra-subject-1")
    response = finish(client, network, idp, entra_claims(), "entra")
    assert response.status_code == 403
    assert last_audit().details["reason"] == "subject_mismatch"


def test_noauth_token_through_the_flow(client, network, idp):
    """An nOAuth token from another tenant is refused end to end."""
    configure("entra")
    allow()
    attacker = entra_claims(
        iss=f"https://login.microsoftonline.com/{OTHER_TENANT}/v2.0",
        tid=OTHER_TENANT,
        email="admin@example.org",
    )
    response = finish(client, network, idp, attacker, "entra")
    assert response.status_code == 403
    assert last_audit().details["reason"] == "issuer"
    assert not AllowlistEntry.objects.get().bound


def test_unverified_google_email_through_the_flow(client, network, idp):
    """An unverified Google email is refused end to end."""
    configure()
    allow()
    response = finish(client, network, idp, google_claims(email_verified=False))
    assert response.status_code == 403
    assert last_audit().details["reason"] == "email_unverified"


def test_wrong_nonce_through_the_flow(client, network, idp):
    """A token minted for another sign-in (its own nonce) is refused."""
    configure()
    allow()
    query = start(client)
    network.response = {
        "access_token": "access",
        "id_token": idp.token(google_claims(nonce="from-another-sign-in")),
    }
    response = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert response.status_code == 403
    assert last_audit().details["reason"] == "nonce"


# --- provider errors --------------------------------------------------------


def test_cancelled_at_the_provider(caplog, client, network):
    """The person cancelling at the provider is a provider_error refusal."""
    configure()
    query = start(client)
    response = client.get(
        "/sign-in/google/callback/",
        {"error": "access_denied", "state": query["state"]},
    )
    assert response.status_code == 403
    assert_logged_not_audited(caplog, "provider_error")


def test_unknown_or_replayed_state(client, network, idp):
    """A callback without a live state (forged or replayed) is refused."""
    configure()
    allow()
    query = start(client)
    finish_response = client.get("/sign-in/google/callback/", {"code": "c"})
    assert finish_response.status_code == 403
    network.response = {
        "access_token": "a",
        "id_token": idp.token(google_claims(nonce=query["nonce"])),
    }
    first = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert first.status_code == 302
    client.post("/sign-out/")
    replay = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert replay.status_code == 403


def test_callback_for_an_unconfigured_provider(caplog, client, network):
    """A callback naming a provider that is not configured is refused."""
    configure()
    response = client.get("/sign-in/entra/callback/", {"code": "c", "state": "s"})
    assert response.status_code == 403
    assert_logged_not_audited(caplog, "provider_error")


def test_key_fetch_failure(caplog, client, network, idp, monkeypatch):
    """If the provider's keys cannot be fetched, sign-in is refused."""
    import requests

    configure()
    allow()

    def down(url):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(signin, "fetch_json", down)
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 403
    assert_logged_not_audited(caplog, "provider_error")


def test_token_problems_through_the_flow(caplog, client, network, idp):
    """A token response without an ID token is refused."""
    configure()
    allow()
    query = start(client)
    network.response = {"access_token": "access"}
    response = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert response.status_code == 403
    assert_logged_not_audited(caplog, "token_missing")


def test_audit_never_holds_the_token_or_address(client, network, idp):
    """Refusal records hold the reason, issuer and subject only."""
    configure()
    finish(client, network, idp, google_claims())
    record = last_audit()
    text = repr((record.actor, record.target, record.details))
    assert "admin@example.org" not in text.lower()
    assert "eyJ" not in text
    assert set(record.details) <= {"reason", "issuer", "subject"}


# --- sessions ---------------------------------------------------------------


def signed_in_entry(client, network, idp):
    """Sign in once and return the bound entry."""
    configure()
    allow()
    finish(client, network, idp, google_claims())
    return AllowlistEntry.objects.get()


def test_removing_the_entry_ends_its_sessions(client, network, idp):
    """A removed administrator's session stops working at once."""
    entry = signed_in_entry(client, network, idp)
    entry.delete()
    assert client.get("/runs/").status_code == 302
    assert not get_user_model().objects.exists()


def test_resetting_the_binding_ends_its_sessions(client, network, idp):
    """Resetting the binding ends sessions and lets a new subject bind."""
    entry = signed_in_entry(client, network, idp)
    entry.reset_binding()
    assert client.get("/runs/").status_code == 302
    entry.refresh_from_db()
    assert not entry.bound and entry.user is None
    finish(client, network, idp, google_claims(sub="new-subject"))
    entry.refresh_from_db()
    assert entry.subject == "new-subject"


def test_backend_never_authenticates():
    """No credentials of any kind authenticate."""
    backend = AllowlistBackend()
    assert backend.authenticate(None, username="admin", password="x") is None
    assert backend.authenticate(None) is None


def test_backend_needs_a_bound_entry(django_user_model):
    """A user without a bound allowlist entry has no session."""
    user = django_user_model.objects.create(username="sync-x")
    assert AllowlistBackend().get_user(user.pk) is None
    entry = allow(user=user)
    assert AllowlistBackend().get_user(user.pk) is None
    entry.issuer, entry.subject = GOOGLE_ISSUER, "s"
    entry.save()
    assert AllowlistBackend().get_user(user.pk) == user


def test_sign_out_needs_post(client, network, idp):
    """Sign-out is a CSRF-protected POST."""
    signed_in_entry(client, network, idp)
    assert client.get("/sign-out/").status_code == 405
    assert client.post("/sign-out/").status_code == 302
    assert client.get("/runs/").status_code == 302


def test_sign_in_works_during_maintenance(client, network, idp, settings, tmp_path):
    """Signing in and out are not configuration changes."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.touch()
    signed_in_entry(client, network, idp)
    assert client.get("/runs/").status_code == 200
    assert client.post("/sign-out/").status_code == 302


@pytest.mark.parametrize(
    "url",
    [
        "/accounts/login/",
        "/accounts/signup/",
        "/accounts/password/reset/",
        "/accounts/3rdparty/",
        "/accounts/oidc/google/login/",
    ],
)
def test_no_allauth_pages_are_routed(client, url):
    """allauth's account, signup, password and connect pages do not exist."""
    response = client.get(url)
    assert response.status_code in (302, 404)
    if response.status_code == 302:
        assert response["Location"].startswith("/sign-in/")


# --- review regressions ------------------------------------------------------


def broken_discovery(monkeypatch):
    """Make the provider's discovery document unreachable."""
    import requests

    def fail(self):
        raise requests.ConnectionError("discovery down")

    monkeypatch.setattr(OpenIDConnectOAuth2Adapter, "openid_config", property(fail))


def test_discovery_failure_at_start(caplog, client, network, monkeypatch):
    """An unreachable provider at the start is an audited refusal, not a 500."""
    configure()
    broken_discovery(monkeypatch)
    response = client.post("/sign-in/start/")
    assert response.status_code == 403
    assert_logged_not_audited(caplog, "provider_error")


def test_discovery_failure_at_callback(caplog, client, network, monkeypatch):
    """An unreachable provider at the callback is an audited refusal."""
    configure()
    query = start(client)
    broken_discovery(monkeypatch)
    response = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert response.status_code == 403
    assert_logged_not_audited(caplog, "provider_error")


def test_a_malformed_discovery_document_is_a_provider_failure(
    caplog, client, network, monkeypatch
):
    """A discovery document without the endpoints Sync needs is the same
    refusal as an unreachable provider, at the start and at the callback."""
    configure()
    query = start(client)
    monkeypatch.setattr(
        OpenIDConnectOAuth2Adapter, "openid_config", property(lambda s: {"issuer": "x"})
    )
    assert client.post("/sign-in/start/").status_code == 403
    response = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert response.status_code == 403
    assert_logged_not_audited(caplog, "provider_error")
    assert "lacks authorization_endpoint" in caplog.text


def test_an_unreadable_keys_document_is_a_provider_failure(
    caplog, client, network, idp, monkeypatch
):
    """Keys that are not JSON are a provider failure, like keys that cannot
    be fetched (``test_key_fetch_failure``)."""
    configure()
    allow()

    def garbage(url):
        raise ValueError("not JSON")

    monkeypatch.setattr(signin, "fetch_json", garbage)
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 403
    assert "could not fetch the provider's keys: ValueError" in caplog.text
    assert_logged_not_audited(caplog, "provider_error")


def test_a_fault_after_the_token_was_verified_is_not_a_provider_failure(
    caplog, client, network, idp, monkeypatch
):
    """A ValueError from Sync's own allowlist code is a 500 with its
    traceback, never "Sign-in didn't finish" or a provider-failure log."""
    configure()
    allow()

    def broken(identity, provider):
        raise ValueError("a fault in Sync")

    monkeypatch.setattr(signin, "admit", broken)
    client.raise_request_exception = False
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 500
    assert "a fault in Sync" in caplog.text  # the traceback, logged
    assert "could not" not in caplog.text
    assert "provider_error" not in caplog.text
    assert not AuditRecord.objects.filter(outcome="refused").exists()


def test_a_broken_preset_is_not_a_provider_failure(client, network, monkeypatch):
    """A preset that cannot be built (Sync's configuration) is a 500 at the
    start and at the callback, not a refusal."""
    configure()
    query = start(client)

    def broken(kind, tenant_id=""):
        raise ValueError("bad tenant")

    monkeypatch.setattr(signin, "preset", broken)
    client.raise_request_exception = False
    assert client.post("/sign-in/start/").status_code == 500
    response = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert response.status_code == 500
    assert not AuditRecord.objects.filter(outcome="refused").exists()


MALFORMED_DISCOVERY = [
    None,
    [],
    "https://idp.example",
    {**DISCOVERY, "authorization_endpoint": ""},
    {**DISCOVERY, "token_endpoint": None},
    {**DISCOVERY, "jwks_uri": 5},
]


@pytest.mark.parametrize("document", MALFORMED_DISCOVERY, ids=repr)
def test_a_malformed_discovery_shape_is_a_provider_failure(
    caplog, client, network, monkeypatch, document
):
    """JSON that is not an object, or an endpoint that is not a non-empty
    string, is refused at the provider boundary, never a TypeError (500)."""
    configure()
    monkeypatch.setattr(
        OpenIDConnectOAuth2Adapter, "openid_config", property(lambda s: document)
    )
    assert client.post("/sign-in/start/").status_code == 403
    assert_logged_not_audited(caplog, "provider_error")
    assert "discovery document" in caplog.text


MALFORMED_KEYS = [None, [], "keys", {"keys": None}, {"keys": {}}, {"keys": [1, 2]}]


@pytest.mark.parametrize("document", MALFORMED_KEYS, ids=repr)
def test_a_malformed_keys_shape_is_a_provider_failure(
    caplog, client, network, idp, monkeypatch, document
):
    """A JWKS that is not an object with a list of key objects is refused at
    the boundary, never an AttributeError or TypeError during verification."""
    configure()
    allow()
    monkeypatch.setattr(signin, "fetch_json", lambda url: document)
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 403
    assert "could not fetch the provider's keys: keys document" in caplog.text
    assert_logged_not_audited(caplog, "provider_error")


def test_mixed_case_entry_is_admitted(client, network, idp):
    """An entry typed with capitals matches the provider's address."""
    configure()
    allow("Admin@Example.ORG ")
    assert AllowlistEntry.objects.get().address == "admin@example.org"
    assert finish(client, network, idp, google_claims()).status_code == 302


def test_case_variants_cannot_both_exist():
    """Uniqueness holds on the normalized address."""
    from django.db import IntegrityError, transaction

    allow("admin@example.org")
    with pytest.raises(IntegrityError), transaction.atomic():
        allow("ADMIN@example.org")


@pytest.mark.parametrize("bad", ["", "not-an-address", "@example.org"])
def test_invalid_entry_address_is_refused(bad):
    """An entry must hold a usable address."""
    with pytest.raises(ValueError):
        allow(bad)


def test_google_issuer_forms_bind_the_same_identity(client, network, idp):
    """Either accepted Google issuer form matches the same binding."""
    configure()
    allow()
    finish(client, network, idp, google_claims(iss="accounts.google.com"))
    assert AllowlistEntry.objects.get().issuer == GOOGLE_ISSUER
    client.post("/sign-out/")
    assert finish(client, network, idp, google_claims()).status_code == 302


def test_reset_binding_is_all_or_nothing(client, network, idp, monkeypatch):
    """If the old user cannot be deleted, the binding is not cleared either."""
    entry = signed_in_entry(client, network, idp)

    def fail(self, *args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(get_user_model(), "delete", fail)
    with pytest.raises(RuntimeError):
        entry.reset_binding()
    entry = AllowlistEntry.objects.get()
    assert entry.bound and entry.user is not None


def test_sign_in_starts_the_session_clocks(client, network, idp):
    """A real sign-in records when the session began."""
    from parishkit.sync.accounts import sessions

    signed_in_entry(client, network, idp)
    session = client.session
    assert session[sessions.SIGNED_IN_AT] == session[sessions.ACTIVE_AT]


@pytest.fixture(autouse=True)
def _info_logs(caplog):
    """Capture the sign-in module's INFO records."""
    caplog.set_level(logging.INFO, logger=signin.__name__)


def test_signing_in_again_rotates_the_session_key(client, network, idp):
    """A second sign-in in the same browser gets a new key; the old one dies."""
    signed_in_entry(client, network, idp)
    old_key = client.session.session_key
    finish(client, network, idp, google_claims())
    assert client.session.session_key != old_key
    from django.contrib.sessions.models import Session

    assert not Session.objects.filter(session_key=old_key).exists()


def test_sign_out_after_the_session_ended(client):
    """Sign out with no live session lands on the plain sign-in page."""
    response = client.post("/sign-out/")
    assert response.status_code == 302
    assert response["Location"] == "/sign-in/"


def test_refusal_offers_another_account_and_keeps_next(client, network, idp):
    """A refused account can retry with the chooser, back to the same page."""
    configure()
    query = start(client, next_url="/logs/")
    network.response = {
        "access_token": "a",
        "id_token": idp.token(google_claims(nonce=query["nonce"])),
    }
    response = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    page = response.content.decode()
    assert response.status_code == 403
    assert "Sign in with a different account" in page
    assert 'name="next" value="/logs/"' in page
    retry = start(client, next_url="/logs/")
    assert retry["prompt"] == "select_account"


def test_refusal_without_provider_offers_nothing(client):
    """With no provider configured there is nothing to retry with."""
    page = client.post("/sign-in/start/").content.decode()
    assert "not set up yet" in page and "<form" not in page


@pytest.mark.parametrize("unsafe", ["//evil.example/", "https://evil.example/"])
def test_retry_never_carries_an_unsafe_next(client, network, monkeypatch, unsafe):
    """A refused start echoes only a same-site next into the retry form."""
    configure()
    broken_discovery(monkeypatch)
    page = client.post("/sign-in/start/", {"next": unsafe}).content.decode()
    assert 'name="next" value="/"' in page
    assert "evil.example" not in page


# --- the real I/O path, with requests stubbed ------------------------------
#
# Everything above stubs fetch_json and the token exchange. These tests run
# allauth's real discovery read and code exchange and Sync's real fetch_json
# (get_requests_session, raise_for_status, json) against a fake requests
# session that answers by URL, so no network is ever touched.

DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"


class FakeResponse:
    """What ``requests`` would return: status, headers, text, json()."""

    def __init__(self, status=200, text="", content_type="application/json"):
        self.status_code = status
        self.text = text
        self.content = text.encode()
        self.headers = {"content-type": content_type}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self):
        return json.loads(self.text)  # JSONDecodeError is a ValueError


def ok(payload):
    """A 200 JSON answer."""
    return FakeResponse(200, json.dumps(payload))


class FakeSession:
    """``requests.Session`` as the provider: one answer per URL, no network.

    An answer may be an exception, raised as the network would.
    """

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        answer = self.routes[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


@pytest.fixture
def provider_io(monkeypatch, idp):
    """The provider's documents by URL; tests replace one to break it."""
    import requests as requests_module

    routes = {
        DISCOVERY_URL: ok(DISCOVERY),
        DISCOVERY["jwks_uri"]: ok(idp.jwks()),
        DISCOVERY["token_endpoint"]: ok({"access_token": "a"}),
    }
    session = FakeSession(routes)
    monkeypatch.setattr(
        DefaultSocialAccountAdapter, "get_requests_session", lambda self: session
    )
    routes["connection_error"] = requests_module.ConnectionError("unreachable")
    return routes


def exchange(client, routes, idp, claims=None):
    """Start, then finish at the callback with the fake token endpoint."""
    query = start(client)
    if claims is not None:
        routes[DISCOVERY["token_endpoint"]] = ok(
            {
                "access_token": "a",
                "id_token": idp.token({**claims, "nonce": query["nonce"]}),
            }
        )
    return client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )


def test_the_real_io_path_signs_in(client, provider_io, idp):
    """With every document served, the real discovery read, code exchange and
    key fetch sign the administrator in (the harness is faithful)."""
    configure()
    allow()
    response = exchange(client, provider_io, idp, google_claims())
    assert response.status_code == 302 and response["Location"] == "/runs/"
    assert client.get("/runs/").status_code == 200


@pytest.mark.parametrize(
    "answer",
    [FakeResponse(500, "down"), FakeResponse(200, "<html>", "text/html")],
    ids=["http-500", "not-json"],
)
def test_a_broken_discovery_answer_is_a_provider_failure(
    caplog, client, provider_io, answer
):
    """An HTTP error or a non-JSON body from discovery refuses the start
    through the real read (raise_for_status, json)."""
    configure()
    provider_io[DISCOVERY_URL] = answer
    assert client.post("/sign-in/start/").status_code == 403
    assert_logged_not_audited(caplog, "provider_error")
    assert "could not reach the provider: HTTPError" in caplog.text or (
        "could not reach the provider: JSONDecodeError" in caplog.text
    )


@pytest.mark.parametrize(
    "answer",
    [FakeResponse(500, "down"), FakeResponse(200, "not json")],
    ids=["http-500", "not-json"],
)
def test_a_broken_keys_answer_is_a_provider_failure(
    caplog, client, provider_io, idp, answer
):
    """An HTTP error or a non-JSON body from the keys endpoint refuses the
    callback through the real fetch_json."""
    configure()
    allow()
    provider_io[DISCOVERY["jwks_uri"]] = answer
    response = exchange(client, provider_io, idp, google_claims())
    assert response.status_code == 403
    assert "could not fetch the provider's keys" in caplog.text
    assert_logged_not_audited(caplog, "provider_error")


@pytest.mark.parametrize(
    "answer, logged",
    [
        (FakeResponse(500, "down"), "OAuth2Error"),
        (FakeResponse(200, json.dumps({"error": "invalid_grant"})), "OAuth2Error"),
        ("connection_error", "ConnectionError"),
    ],
    ids=["http-500", "no-token", "unreachable"],
)
def test_a_failed_code_exchange_is_an_unaudited_refusal(
    caplog, client, provider_io, idp, answer, logged
):
    """The code exchange failing (an error status, no token, the network)
    is "Sign-in didn't finish": logged with the exception's class name only,
    never audited, nobody signed in."""
    configure()
    allow()
    provider_io[DISCOVERY["token_endpoint"]] = (
        provider_io["connection_error"] if answer == "connection_error" else answer
    )
    response = exchange(client, provider_io, idp)
    assert response.status_code == 403
    assert "didn't finish" in html.unescape(response.content.decode())
    assert f"sign-in did not finish: {logged}" in caplog.text
    assert_logged_not_audited(caplog, "provider_error")
    assert client.get("/runs/").status_code == 302


def test_provider_changed_during_sign_in_does_not_bind(
    client, network, idp, monkeypatch
):
    """A token verified against the old configuration cannot bind afterwards."""
    configure()
    allow()
    real = signin.identity_from_claims

    def change_provider(*args, **kwargs):
        IdentityProvider.configure("google", "another-client")
        return real(*args, **kwargs)

    monkeypatch.setattr(signin, "identity_from_claims", change_provider)
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 403
    assert not AllowlistEntry.objects.get().bound


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": "another-client"},
        {"kind": "entra", "client_id": CLIENT_ID, "tenant_id": TENANT},
    ],
    ids=["client-id", "provider"],
)
def test_provider_changed_during_the_code_exchange_is_refused(
    caplog, client, network, idp, monkeypatch, change
):
    """Host recovery changing the provider while the code is exchanged: the
    token belongs to the old app, so "Sign-in didn't finish" (logged, not
    audited, no token recorded) and nothing binds, even though the new
    configuration is read after the exchange."""
    configure()
    allow()
    real = signin.SyncOIDCAdapter.get_access_token_data

    def exchange_then_change(self, *args, **kwargs):
        answer = real(self, *args, **kwargs)
        IdentityProvider.configure(
            change.get("kind", "google"),
            change["client_id"],
            change.get("tenant_id", ""),
        )
        return answer

    monkeypatch.setattr(
        signin.SyncOIDCAdapter, "get_access_token_data", exchange_then_change
    )
    response = finish(client, network, idp, google_claims())
    assert response.status_code == 403
    assert "didn't finish" in html.unescape(response.content.decode())
    assert not AllowlistEntry.objects.get().bound
    assert_logged_not_audited(caplog, "provider_error")
    assert "id_token" not in caplog.text


def test_the_app_carries_the_configuration_it_was_built_from():
    """exchanged_with() returns exactly the kind, client ID and tenant the
    app was built with, never the current row."""
    row = IdentityProvider(kind="entra", client_id=CLIENT_ID, tenant_id=TENANT)
    used = signin.exchanged_with(signin.build_app(row, "secret"))
    assert (used.kind, used.client_id, used.tenant_id) == ("entra", CLIENT_ID, TENANT)


# --- the step-up sign-in (credential-store spec, "Display and reveal") ------


def test_an_ordinary_sign_in_asks_for_no_fresh_authentication(client, network, idp):
    """No max_age, the account chooser as ever, and Reveal stays closed
    even when the provider sends a fresh ``auth_time``."""
    from parishkit.sync.accounts import sessions

    configure()
    allow()
    query = start(client)
    assert "max_age" not in query and query["prompt"] == "select_account"
    finish(client, network, idp, google_claims(auth_time=int(time.time())))
    session = client.session
    assert sessions.REAUTH_AT not in session
    assert sessions.REAUTH_UNCONFIRMED not in session
    assert last_audit().details == {}


@pytest.mark.parametrize(
    ("kind", "prompt"), [("google", "select_account"), ("entra", "login")]
)
def test_a_step_up_asks_for_a_fresh_authentication(client, network, kind, prompt):
    """max_age=0 always; prompt=login for Entra only, since Google
    documents none, consent and select_account."""
    configure(kind)
    query = start(client, reauth="1")
    assert (query["max_age"], query["prompt"]) == ("0", prompt)


def step_up(client, network, idp, auth_time, **kwargs):
    """Sign in with a step-up whose token carries ``auth_time`` (or none)."""
    configure()
    allow()
    claims = google_claims(auth_time=auth_time)
    return finish(client, network, idp, claims, form={"reauth": "1"}, **kwargs)


@pytest.mark.parametrize("age", [0, 60, 280, -50])
def test_a_fresh_auth_time_opens_reveal(client, network, idp, age):
    """A step-up whose token says the provider authenticated within the
    last 5 minutes (a clock up to 60 s ahead allowed) opens Reveal."""
    from parishkit.sync.accounts import sessions

    at = int(time.time()) - age
    assert step_up(client, network, idp, at).status_code == 302
    session = client.session
    assert session[sessions.REAUTH_AT] == pytest.approx(min(at, time.time()), abs=2)
    assert sessions.REAUTH_UNCONFIRMED not in session
    assert last_audit().details == {"step_up": "fresh"}


@pytest.mark.parametrize("age", [None, 301, 3600, -120])
def test_a_stale_or_missing_auth_time_signs_in_but_keeps_reveal_closed(
    client, network, idp, age
):
    """The sign-in succeeds; Reveal stays closed and the session says why."""
    from parishkit.sync.accounts import sessions

    at = None if age is None else int(time.time()) - age
    response = step_up(client, network, idp, at)
    assert (response.status_code, response["Location"]) == (302, "/runs/")
    assert client.get("/runs/").status_code == 200
    session = client.session
    assert sessions.REAUTH_AT not in session
    assert session[sessions.REAUTH_UNCONFIRMED] is True
    assert last_audit().details == {"step_up": "not_fresh"}


def test_a_forged_callback_query_opens_nothing(client, network, idp):
    """Step-up and next come from the sign-in's server-side state: a
    callback whose query adds reauth or an off-site next neither opens
    Reveal nor redirects there."""
    from parishkit.sync.accounts import sessions

    configure()
    allow()
    claims = google_claims(auth_time=int(time.time()))
    extra = {"reauth": "1", "next": "https://evil.example/"}
    response = finish(client, network, idp, claims, extra=extra)
    assert response["Location"] == "/runs/"
    assert sessions.REAUTH_AT not in client.session


@pytest.mark.parametrize("unsafe", ["https://evil.example/", "//evil.example/"])
def test_the_step_up_page_keeps_next_on_this_site(client, network, unsafe):
    """The sign-in page carries reauth into its form, and next only when it
    is a path on this site."""
    configure()
    page = client.get("/sign-in/", {"next": "/credentials/a.b/", "reauth": "1"})
    body = page.content.decode()
    assert 'name="reauth" value="1"' in body
    assert 'name="next" value="/credentials/a.b/"' in body
    assert "asks you to confirm it" in html.unescape(body)
    body = client.get("/sign-in/", {"next": unsafe, "reauth": "1"}).content.decode()
    assert 'name="next" value="/"' in body and "evil.example" not in body
    assert 'name="reauth"' not in client.get("/sign-in/").content.decode()
