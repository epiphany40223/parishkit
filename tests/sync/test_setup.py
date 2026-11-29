"""First-run setup: the one-time token and the wizard."""

import base64
import hashlib
import logging

import pytest
from django.test import Client

from parishkit.sync import secrets
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.setup import tokens
from parishkit.sync.setup.models import IDENTITY, SETUP, SetupToken

from .oidc import CLIENT_ID, TENANT

pytestmark = [pytest.mark.django_db, pytest.mark.setup_unfinished]

SECRET = "client-secret-value"
UNFINISHED = b"setup isn't finished"
GOOGLE_STEP = {"kind": "google", "client_id": CLIENT_ID, "client_secret": SECRET}


def claim(client, token):
    """Enter ``token`` on the setup page."""
    return client.post("/setup/", {"token": token})


def run_wizard(client, scope=SETUP, **provider):
    """Claim a fresh token and complete every step of ``scope``."""
    assert claim(client, tokens.issue(scope)).status_code == 302
    client.post("/setup/provider/", {**GOOGLE_STEP, **provider})
    if scope == SETUP:
        client.post("/setup/administrator/", {"address": "Admin@Example.org"})
        client.post("/setup/escrow/", {})
        client.post("/setup/timezone/", {"timezone": "America/Chicago"})
    return client.post("/setup/finish/")


def audit_text():
    """Everything the audit trail holds, as one string."""
    return repr(list(AuditRecord.objects.values()))


# --- the token ---------------------------------------------------------------


def test_token_has_at_least_128_bits():
    """The token carries at least 128 random bits, and each one is new."""
    first, second = tokens.issue(SETUP), tokens.issue(SETUP)
    assert len(base64.urlsafe_b64decode(first + "==")) * 8 >= 128
    assert first != second


def test_token_is_stored_only_as_a_hash():
    """Only the SHA-256 is stored; the token is in no column."""
    token = tokens.issue(SETUP)
    row = SetupToken.objects.get()
    assert row.digest == hashlib.sha256(token.encode()).hexdigest()
    assert token not in repr(list(SetupToken.objects.values()))


def test_token_is_compared_in_constant_time(client, monkeypatch):
    """Claiming compares digests with hmac.compare_digest, token or not."""
    calls = []
    real = tokens.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(tokens.hmac, "compare_digest", spy)
    claim(client, "wrong")
    assert len(calls) == 1
    tokens.issue(SETUP)
    claim(client, "wrong")
    assert len(calls) == 2


def test_wrong_token_is_refused_logged_not_audited(client, caplog):
    """A wrong token is a 403; anyone can send one, so it is only logged."""
    tokens.issue(SETUP)
    caplog.set_level(logging.INFO)
    response = claim(client, "not-the-token")
    assert response.status_code == 403
    assert b"not valid" in response.content
    assert "setup token refused" in caplog.text
    assert not AuditRecord.objects.exists()


def test_token_is_single_use(client):
    """The first browser claims it; another browser cannot use it again."""
    token = tokens.issue(SETUP)
    assert claim(client, token)["Location"] == "/setup/provider/"
    assert claim(Client(), token).status_code == 403
    assert client.get("/setup/provider/").status_code == 200


def test_claim_rotates_the_session_key(client):
    """Claiming starts a new session, like signing in."""
    client.get("/setup/")
    before = client.session.session_key
    claim(client, tokens.issue(SETUP))
    assert client.session.session_key != before


def test_new_token_replaces_the_old_one_and_its_claim(client):
    """Issuing again stops the earlier token and the wizard that claimed it."""
    old = tokens.issue(SETUP)
    claim(client, old)
    new = tokens.issue(SETUP)
    assert client.get("/setup/provider/")["Location"] == "/setup/"
    assert claim(Client(), old).status_code == 403
    assert claim(Client(), new).status_code == 302


def test_finishing_invalidates_the_token(client):
    """After Finish the token is gone and the wizard closes."""
    token = tokens.issue(SETUP)
    claim(client, token)
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    client.post("/setup/escrow/", {})
    client.post("/setup/timezone/", {"timezone": "UTC"})
    assert client.post("/setup/finish/")["Location"] == "/sign-in/"
    assert not SetupToken.objects.exists()
    assert client.get("/setup/finish/")["Location"] == "/setup/"
    assert claim(Client(), token).status_code == 403


# --- the wizard --------------------------------------------------------------


def test_whole_wizard_opens_sign_in(client):
    """Completing every step configures sign-in and opens it."""
    assert not CoreSettings.setup_finished()
    assert UNFINISHED in client.get("/sign-in/").content
    run_wizard(client)
    assert CoreSettings.setup_finished()
    assert CoreSettings.load().timezone == "America/Chicago"
    assert AllowlistEntry.objects.get().address == "admin@example.org"
    provider = IdentityProvider.current()
    assert (provider.kind, provider.client_id) == ("google", CLIENT_ID)
    assert secrets.get(IdentityProvider.CLIENT_SECRET) == SECRET
    assert b"Sign in with Google" in client.get("/sign-in/").content
    assert [r.action for r in AuditRecord.objects.order_by("pk")] == [
        "setup.token_claimed",
        "identity_provider.set",
        "allowlist.add",
        "settings.set",
        "setup.finished",
    ]


def test_sign_in_stays_closed_until_setup_finishes(client):
    """A provider saved at the first step does not open sign-in yet."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    assert IdentityProvider.current() is not None
    assert UNFINISHED in Client().get("/sign-in/").content
    assert UNFINISHED in Client().post("/sign-in/start/").content


def test_steps_open_in_order(client):
    """A later step sends the browser back to the first unfinished one."""
    claim(client, tokens.issue(SETUP))
    assert client.get("/setup/timezone/")["Location"] == "/setup/provider/"
    client.post("/setup/provider/", GOOGLE_STEP)
    assert client.get("/setup/timezone/")["Location"] == "/setup/administrator/"
    page = client.get("/setup/administrator/").content.decode()
    assert "Step 2 of 5" in page and 'href="/setup/provider/"' in page


def test_wizard_needs_a_claimed_token(client):
    """Without a claim every step sends the browser to the token page."""
    tokens.issue(SETUP)
    assert client.get("/setup/provider/")["Location"] == "/setup/"
    assert client.post("/setup/provider/", GOOGLE_STEP)["Location"] == "/setup/"
    assert IdentityProvider.current() is None


def test_unknown_step_is_404(client):
    """Only the scope's steps exist."""
    claim(client, tokens.issue(SETUP))
    assert client.get("/setup/nonsense/").status_code == 404


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"kind": "other"}, "Choose Google or Microsoft"),
        ({"client_id": ""}, "client ID"),
        ({"client_secret": ""}, "client secret"),
        ({"kind": "entra", "tenant_id": "common"}, "tenant"),
        ({"kind": "entra", "tenant_id": ""}, "tenant"),
    ],
)
def test_provider_step_validation(client, fields, message):
    """Each missing or wrong provider value is explained; nothing is saved."""
    claim(client, tokens.issue(SETUP))
    response = client.post("/setup/provider/", {**GOOGLE_STEP, **fields})
    assert response.status_code == 400
    assert message in response.content.decode()
    assert IdentityProvider.current() is None


def test_entra_provider_with_tenant(client):
    """Microsoft needs the tenant GUID, which is saved."""
    claim(client, tokens.issue(SETUP))
    response = client.post(
        "/setup/provider/", {**GOOGLE_STEP, "kind": "entra", "tenant_id": TENANT}
    )
    assert response.status_code == 302
    assert IdentityProvider.current().tenant_id == TENANT


def test_client_secret_is_never_shown_and_kept_when_blank(client):
    """The page only says a secret is set; an empty field keeps it."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    page = client.get("/setup/provider/").content.decode()
    assert SECRET not in page and "A client secret is saved" in page
    client.post("/setup/provider/", {**GOOGLE_STEP, "client_secret": ""})
    assert secrets.get(IdentityProvider.CLIENT_SECRET) == SECRET
    assert SECRET not in audit_text()


def test_redirect_uris_are_shown(client):
    """The provider step names the callback to register."""
    claim(client, tokens.issue(SETUP))
    page = client.get("/setup/provider/").content.decode()
    assert "http://testserver/sign-in/google/callback/" in page
    assert "http://testserver/sign-in/entra/callback/" in page


def test_administrator_step_needs_an_address(client):
    """The first administrator is required and must be an address."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    assert client.post("/setup/administrator/", {"address": ""}).status_code == 400
    assert client.post("/setup/administrator/", {"address": "x"}).status_code == 400
    assert not AllowlistEntry.objects.exists()


def test_escrow_step_without_keys_continues(client):
    """Until #2213 there are no keys; the step explains and lets setup go on."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    assert b"not available yet" in client.get("/setup/escrow/").content
    assert client.post("/setup/escrow/", {})["Location"] == "/setup/timezone/"


def test_escrow_step_with_keys_needs_confirmation(client, monkeypatch):
    """When the seam returns keys, they are shown and must be confirmed."""
    monkeypatch.setattr(secrets, "escrow_keys", lambda: [("k1", "KEY-ONE")])
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    assert b"KEY-ONE" in client.get("/setup/escrow/").content
    assert client.post("/setup/escrow/", {}).status_code == 400
    assert client.post("/setup/escrow/", {"stored": "yes"}).status_code == 302
    assert "KEY-ONE" not in audit_text()


def test_timezone_must_be_a_real_zone(client):
    """Only IANA timezone names are accepted."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    client.post("/setup/escrow/", {})
    response = client.post("/setup/timezone/", {"timezone": "Mars/Olympus"})
    assert response.status_code == 400
    assert CoreSettings.load().timezone == ""  # none saved


def test_wizard_changes_are_refused_during_maintenance(client, settings, tmp_path):
    """The maintenance barrier refuses the wizard's saves."""
    token = tokens.issue(SETUP)
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.touch()
    assert claim(client, token).status_code == 503
    assert SetupToken.objects.get().claimed_at is None


def test_token_never_reaches_the_audit_trail(client):
    """Neither the token nor the client secret is audited."""
    token = tokens.issue(SETUP)
    claim(client, token)
    client.post("/setup/provider/", GOOGLE_STEP)
    text = audit_text()
    assert token not in text and SECRET not in text


# --- the identity-provider-only wizard (host recovery) ----------------------


def test_recovery_token_opens_only_the_provider_step(client):
    """After setup, a recovery token reaches the provider step and Finish."""
    run_wizard(Client())
    claim(client, tokens.issue(IDENTITY))
    assert client.get("/setup/administrator/").status_code == 404
    response = client.post(
        "/setup/provider/",
        {**GOOGLE_STEP, "client_id": "new-client", "client_secret": "new-secret"},
    )
    assert response["Location"] == "/setup/finish/"
    assert client.post("/setup/finish/")["Location"] == "/sign-in/"
    assert IdentityProvider.current().client_id == "new-client"
    assert not SetupToken.objects.exists()


def test_changing_the_client_resets_bindings(client, django_user_model):
    """A new client or provider resets bindings; a new secret alone does not."""
    run_wizard(Client())
    user = django_user_model.objects.create(username="sync-1")
    AllowlistEntry.objects.update(issuer="i", subject="s", user=user)
    claim(client, tokens.issue(IDENTITY))
    client.post("/setup/provider/", {**GOOGLE_STEP, "client_secret": "rotated"})
    assert AllowlistEntry.objects.get().bound
    client.post(
        "/setup/provider/",
        {**GOOGLE_STEP, "client_id": "another", "client_secret": "another-secret"},
    )
    entry = AllowlistEntry.objects.get()
    assert not entry.bound and entry.user is None
    assert not django_user_model.objects.exists()
    details = AuditRecord.objects.filter(action="identity_provider.set").first().details
    assert details["bindings_reset"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": "another"},
        {"kind": "entra", "tenant_id": TENANT},
    ],
)
def test_new_client_needs_its_own_secret(client, change):
    """The saved secret is kept only for the same client; else it is asked for."""
    run_wizard(Client())
    claim(client, tokens.issue(IDENTITY))
    response = client.post(
        "/setup/provider/", {**GOOGLE_STEP, "client_secret": "", **change}
    )
    assert response.status_code == 400
    assert "client secret for this provider" in response.content.decode()
    assert IdentityProvider.current().client_id == CLIENT_ID


def test_finish_summary_names_microsoft(client):
    """The summary names the provider that was chosen."""
    claim(client, tokens.issue(SETUP))
    client.post(
        "/setup/provider/", {**GOOGLE_STEP, "kind": "entra", "tenant_id": TENANT}
    )
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    client.post("/setup/escrow/", {})
    client.post("/setup/timezone/", {"timezone": "UTC"})
    page = client.get("/setup/finish/").content.decode()
    assert "Provider: Microsoft" in page


def test_finish_does_not_consume_a_replacement_token(client, monkeypatch):
    """A token issued by the host while Finish runs stays usable."""
    from parishkit.sync.setup import views

    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    client.post("/setup/escrow/", {})
    client.post("/setup/timezone/", {"timezone": "UTC"})
    replacement = []
    real_finish = tokens.finish

    def racing_finish(request, token):
        replacement.append(tokens.issue(SETUP))
        return real_finish(request, token)

    monkeypatch.setattr(views.tokens, "finish", racing_finish)
    response = client.post("/setup/finish/")
    assert response.status_code == 400
    assert "replaced" in response.content.decode()
    assert not CoreSettings.setup_finished()
    assert claim(Client(), replacement[0]).status_code == 302


def test_provider_change_rolls_back_if_the_secret_cannot_be_saved(client, monkeypatch):
    """Provider, binding resets and secret commit together or not at all."""
    run_wizard(Client())
    claim(client, tokens.issue(IDENTITY))

    def fail(name, value):
        raise RuntimeError("disk full")

    monkeypatch.setattr(secrets, "put", fail)
    with pytest.raises(RuntimeError):
        client.post(
            "/setup/provider/",
            {**GOOGLE_STEP, "client_id": "another", "client_secret": "new"},
        )
    assert IdentityProvider.current().client_id == CLIENT_ID
    assert not AuditRecord.objects.filter(
        action="identity_provider.set", details__client_id="another"
    ).exists()


def test_step_save_rechecks_the_claim(client, monkeypatch):
    """A token replaced after the page check cannot still save a step."""
    from parishkit.sync.setup import views

    claim(client, tokens.issue(SETUP))
    real = tokens.claimed
    calls = []

    def replaced_after_first_check(request):
        calls.append(1)
        if len(calls) == 2:
            tokens.issue(SETUP)
        return real(request)

    monkeypatch.setattr(views.tokens, "claimed", replaced_after_first_check)
    response = client.post("/setup/provider/", GOOGLE_STEP)
    assert response["Location"] == "/setup/"
    assert IdentityProvider.current() is None


# --- before setup has finished ------------------------------------------------


@pytest.mark.parametrize("url", ["/", "/runs/", "/settings/", "/sign-in/"])
def test_pages_say_setup_is_unfinished(client, url):
    """Every page says setup isn't finished and links to the wizard."""
    response = client.get(url)
    page = response.content.decode()
    assert response.status_code == 200
    assert "setup isn't finished" in page and 'href="/setup/"' in page


def test_refresh_before_setup_gets_json(client):
    """An automatic refresh gets a status it can act on."""
    response = client.get("/runs/", HTTP_X_PARISHKIT_READ="passive")
    assert response.status_code == 409
    assert response.json() == {"error": "setup_unfinished"}


def test_health_and_wizard_work_before_setup(client):
    """Only the health check and the wizard are reachable before setup."""
    assert client.get("/health").status_code == 200
    assert b"Setup token" in client.get("/setup/").content


def test_pages_work_once_setup_has_finished(client):
    """After setup the usual sign-in requirement applies."""
    CoreSettings.load().finish_setup()
    assert client.get("/runs/")["Location"].startswith("/sign-in/")


def test_stepper_shows_each_steps_state(client):
    """Done steps link back; the current step is marked; later ones wait."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    page = client.get("/setup/administrator/").content.decode()
    assert '<a href="/setup/provider/">Identity provider</a> (done)' in page
    assert '<span aria-current="step">First administrator</span> (current step)' in page
    assert "<span>Key escrow</span> (to do)" in page
    assert 'href="/setup/escrow/"' not in page
