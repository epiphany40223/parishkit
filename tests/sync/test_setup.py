"""First-run setup: the one-time setup code (token) and the wizard.

Sync UI spec, "First-run setup wizard"; UI-R-014, UI-R-015, UI-R-017,
UI-R-040.
"""

import base64
import hashlib
import html
import logging
import re

import pytest

from parishkit.sync import secrets
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.secrets import keyring
from parishkit.sync.setup import tokens
from parishkit.sync.setup.models import IDENTITY, SETUP, SetupToken

from .leaks import encodings
from .oidc import CLIENT_ID, TENANT
from .wizard_client import WizardClient, revision_on

pytestmark = [pytest.mark.django_db, pytest.mark.setup_unfinished]

SECRET = "client-secret-value"
UNFINISHED = b"setup isn't finished"
GOOGLE_STEP = {"kind": "google", "client_id": CLIENT_ID, "client_secret": SECRET}


@pytest.fixture
def client():
    """A client that submits steps from the step's page, as a browser does
    (``WizardClient``), so each save carries the page's revision."""
    return WizardClient()


def claim(client, token):
    """Enter ``token`` on the setup page (the page calls it a code)."""
    return client.post("/setup/", {"code": token})


def run_wizard(client, scope=SETUP, **provider):
    """Claim a fresh token and complete every step of ``scope``."""
    assert claim(client, tokens.issue(scope)).status_code == 302
    client.post("/setup/provider/", {**GOOGLE_STEP, **provider})
    if scope == SETUP:
        client.post("/setup/administrator/", {"address": "Admin@Example.org"})
        client.post("/setup/escrow/", {"key_saved": "yes"})
        client.post("/setup/timezone/", {"timezone": "America/Chicago"})
    return client.post("/setup/finish/")


def text(response):
    """A response's page as text, entities decoded."""
    return html.unescape(response.content.decode())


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
    # Each refused code is compared twice: as the code to claim, and as a
    # code another browser already used (so the page can say which).
    claim(client, "wrong")
    assert len(calls) == 2
    tokens.issue(SETUP)
    claim(client, "wrong")
    assert len(calls) == 4
    assert all(len(a) == len(b) == 64 for a, b in calls)


def test_wrong_token_is_refused_logged_not_audited(client, caplog):
    """A wrong token is a 403; anyone can send one, so it is only logged."""
    tokens.issue(SETUP)
    caplog.set_level(logging.INFO)
    response = claim(client, "not-the-token")
    assert response.status_code == 403
    assert "This setup code doesn't work" in text(response)
    assert "setup code refused" in caplog.text
    assert not AuditRecord.objects.exists()


def test_token_is_single_use(client):
    """The first browser claims it; another browser cannot use it again."""
    token = tokens.issue(SETUP)
    assert claim(client, token)["Location"] == "/setup/provider/"
    used = claim(WizardClient(), token)
    assert used.status_code == 403
    assert "already entered in another browser" in used.content.decode()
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
    assert claim(WizardClient(), old).status_code == 403
    assert claim(WizardClient(), new).status_code == 302


def test_finishing_invalidates_the_token(client):
    """After Finish the token is gone and the wizard closes."""
    token = tokens.issue(SETUP)
    claim(client, token)
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    client.post("/setup/escrow/", {"key_saved": "yes"})
    client.post("/setup/timezone/", {"timezone": "UTC"})
    assert client.post("/setup/finish/")["Location"] == "/setup/"
    assert not SetupToken.objects.exists()
    assert client.get("/setup/finish/")["Location"] == "/setup/"
    assert claim(WizardClient(), token).status_code == 403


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
        "keyring.escrow_confirmed",
        "settings.set",
        "setup.finished",
    ]


def test_sign_in_stays_closed_until_setup_finishes(client):
    """A provider saved at the first step does not open sign-in yet."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    assert IdentityProvider.current() is not None
    assert UNFINISHED in WizardClient().get("/sign-in/").content
    assert UNFINISHED in WizardClient().post("/sign-in/start/").content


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


@pytest.mark.parametrize(
    ("provider", "label", "help_text", "refusal"),
    [
        (
            {},
            "First administrator's email address",
            "Their own parish staff account, the one they sign in with. Only exact "
            "addresses on Sync's list can sign in.",
            "Enter the email address the first administrator signs in with",
        ),
        (
            {"kind": "entra", "tenant_id": TENANT},
            "First administrator's Microsoft 365 sign-in name",
            "Microsoft Entra admin center: it is the User principal name",
            "Enter the Microsoft 365 sign-in name of the first administrator",
        ),
    ],
    ids=["google", "entra"],
)
def test_the_administrator_step_asks_for_what_sync_compares(
    client, provider, label, help_text, refusal
):
    """Entra's user principal name often is not the person's email address, which
    would lock the first administrator out."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", {**GOOGLE_STEP, **provider})
    page = text(client.get("/setup/administrator/"))
    assert f'for="w-admin">{label}</label>' in page
    assert help_text in page.split('id="w-admin-help">')[1].split("</p>")[0]
    assert 'aria-describedby="w-admin-help w-admin-error"' in field_tag(page, "w-admin")
    assert ("Microsoft 365" in page) is bool(provider)
    page = text(client.post("/setup/administrator/", {"address": "x"}))
    assert refusal in page


ENTRA_STEP = {**GOOGLE_STEP, "kind": "entra", "tenant_id": TENANT}


def saved_kind_of(client, step):
    """Save the provider step as ``step``; where setup leads then."""
    return client.post("/setup/provider/", step)["Location"]


def test_another_kind_of_provider_asks_for_the_administrator_again(client):
    """The address fitted the other provider. Setup cannot finish past it."""
    through(client, "finish")
    assert saved_kind_of(client, GOOGLE_STEP) == "/setup/finish/"
    assert "Microsoft 365" not in text(client.get("/setup/finish/"))
    assert saved_kind_of(client, ENTRA_STEP) == "/setup/administrator/"
    for name in ("escrow", "timezone", "finish"):
        answer = client.get(f"/setup/{name}/")
        assert answer["Location"] == "/setup/administrator/"
    assert client.get("/setup/")["Location"] == "/setup/administrator/"
    assert client.post("/setup/finish/")["Location"] == "/setup/administrator/"
    assert "First administrator" in text(client.get("/setup/left/"))
    page = text(client.get("/setup/administrator/"))
    (entry,) = AllowlistEntry.objects.all()
    assert f'value="{entry.address}"' in field_tag(page, "w-admin")
    answer = client.post("/setup/administrator/", {"address": "upn@example.org"})
    assert answer["Location"] == "/setup/finish/"
    page = text(client.get("/setup/finish/"))
    assert '<p>upn@example.org</p><p class="small muted">Microsoft 365 sign-in' in page
    assert saved_kind_of(client, ENTRA_STEP) == "/setup/finish/"


def test_a_page_that_asked_for_the_other_kinds_name_is_out_of_date(client):
    """Another tab changed the provider after this one opened the step."""
    through(client, "escrow")
    opened = client.get("/setup/administrator/").content.decode()
    shown = re.search(r'name="revision" value="([^"]+)"', opened)[1]
    assert saved_kind_of(client, ENTRA_STEP) == "/setup/administrator/"
    answer = client.post(
        "/setup/administrator/", {"address": "pat@example.org", "revision": shown}
    )
    assert answer.status_code == 409
    page = text(answer)
    assert "This page is out of date" in page
    assert "First administrator's Microsoft 365 sign-in name" in page
    assert 'value="pat@example.org"' in field_tag(page, "w-admin")
    assert client.get("/setup/finish/")["Location"] == "/setup/administrator/"
    assert not AllowlistEntry.objects.filter(address="pat@example.org").exists()


def test_recovery_says_which_names_the_list_needs(client):
    """It has no step for the list, and shows none of it."""
    AllowlistEntry.objects.create(address="admin@example.org")
    CoreSettings.load().finish_setup()
    claim(client, tokens.issue(IDENTITY))
    for step, name in (
        (ENTRA_STEP, "Microsoft 365 sign-in name"),
        (GOOGLE_STEP, "email address"),
    ):
        assert saved_kind_of(client, step) == "/setup/finish/"
        page = text(client.get("/setup/finish/"))
        assert f"Each must be on Sync's list with their {name}." in page
        assert "<code>sudo parishkit-sync recover add NAME</code>" in page
        assert "admin@example.org" not in page


def info_notice(page: str, title: str) -> str:
    """The info status notice titled ``title`` (UI-R-022: an icon, a title
    and words); fails if the page has no such notice."""
    start = page.rindex('<div class="notice notice-info">', 0, page.index(title))
    notice = page[start : page.index("</div>\n", page.index(title))]
    assert 'href="/static/parishkit/icons.svg#i-info"' in notice
    assert f'<p class="notice-title">{title}</p>' in notice
    return notice


def test_escrow_step_without_keys_refuses_and_names_the_command(
    client, settings, monkeypatch
):
    """#2213 slice 4 (mandatory escrow): with no key the step names the host
    command that creates one, Continue is unavailable with its reason, and
    a save is refused (UI-R-015: the summary links the notice), so setup
    cannot go on. The provider step stores its secret first, which needs a
    key, so the keyring goes away only after it, and the stored secret is
    hidden (a stored credential with no key is a lost keyring, pinned
    below)."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    settings.SYNC_KEYRING_DIR = None
    monkeypatch.setattr(secrets, "any_stored", lambda: False)
    page = text(client.get("/setup/escrow/"))
    assert "There is no master key yet" in page
    assert f"“{secrets.CREATE_KEY_COMMAND}”" in page
    assert "No master key to save yet" not in page
    assert 'data-unavailable="prerequisite"' in page
    assert "Fix the master key problem above to continue." in page
    refused = client.post("/setup/escrow/", {"key_saved": "yes"})
    assert refused.status_code == 400
    page = text(refused)
    assert 'href="#w-keyring"' in page and secrets.CREATE_KEY_COMMAND in page
    assert "escrow" not in client.session["sync_setup_done"]
    assert client.get("/setup/timezone/")["Location"] == "/setup/escrow/"
    assert not AuditRecord.objects.filter(action="keyring.escrow_confirmed").exists()


def test_finish_refuses_without_a_key(client, settings, monkeypatch):
    """A keyring emptied after the escrow step: Review and finish names the
    command that creates a key and will not finish."""
    through(client, "finish")
    settings.SYNC_KEYRING_DIR = None
    monkeypatch.setattr(secrets, "any_stored", lambda: False)
    page = text(client.get("/setup/finish/"))
    assert secrets.CREATE_KEY_COMMAND in page
    assert "Sync cannot use its master keys" not in page
    refused = client.post("/setup/finish/", {})
    assert refused.status_code == 400 and 'href="#w-keyring"' in text(refused)
    assert not CoreSettings.setup_finished()


def escrowed():
    """The keys recorded as escrowed, as (key ID, fingerprint), read through
    the store's own API (the model is the store's alone)."""
    return [
        (key.key_id, key.fingerprint)
        for key in secrets.escrow_keys()
        if key not in secrets.unescrowed()
    ]


def test_escrow_step_with_keys_needs_confirmation(client, monkeypatch):
    """When the seam returns keys, they are shown and must be confirmed;
    ticking records escrow for each key shown, with one audit record that
    names the keys by ID and fingerprint only."""
    keys = [
        secrets.EscrowKey("k1", "/etc/parishkit-sync/keys/k1.key", "3f9a 61c2"),
        secrets.EscrowKey("k2", "/etc/parishkit-sync/keys/k2.key", "0be4 7d18"),
    ]
    monkeypatch.setattr(secrets, "escrow_keys", lambda: keys)
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    assert b"/keys/k1.key" in client.get("/setup/escrow/").content
    assert client.post("/setup/escrow/", {}).status_code == 400
    assert secrets.unescrowed() == keys
    assert client.post("/setup/escrow/", {"key_saved": "yes"}).status_code == 302
    assert secrets.unescrowed() == []
    assert escrowed() == [("k1", "3f9a 61c2"), ("k2", "0be4 7d18")]
    (record,) = AuditRecord.objects.filter(action="keyring.escrow_confirmed")
    assert record.actor == "setup wizard"
    assert record.details == {
        "keys": [
            {"key_id": "k1", "fingerprint": "3f9a 61c2"},
            {"key_id": "k2", "fingerprint": "0be4 7d18"},
        ]
    }
    assert not AuditRecord.objects.filter(action="setup.escrow_confirmed").exists()


def test_a_key_added_since_needs_its_own_tick(client, monkeypatch):
    """A revisited escrow step starts ticked only while every key shown is
    confirmed, and a tick refused as out of date (it was given for other
    keys) comes back unticked, so a new key is never confirmed by an old
    tick."""
    k1 = secrets.EscrowKey("k1", "/etc/parishkit-sync/keys/k1.key", "3f9a 61c2")
    k2 = secrets.EscrowKey("k2", "/etc/parishkit-sync/keys/k2.key", "0be4 7d18")
    keys = [k1]
    monkeypatch.setattr(secrets, "escrow_keys", lambda: list(keys))
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    old = client.get("/setup/escrow/").content.decode()
    old_revision = re.search(r'name="revision" value="([^"]+)"', old).group(1)
    assert (
        client.post(
            "/setup/escrow/", {"key_saved": "yes", "revision": old_revision}
        ).status_code
        == 302
    )
    assert (
        'id="w-key-saved" name="key_saved" value="yes" autocomplete="off" checked'
        in (client.get("/setup/escrow/").content.decode())
    )
    keys.append(k2)
    page = client.get("/setup/escrow/").content.decode()
    assert "/keys/k2.key" in page
    assert re.search(r'id="w-key-saved"[^>]* checked', page) is None
    stale = client.post(
        "/setup/escrow/", {"key_saved": "yes", "revision": old_revision}
    )
    assert stale.status_code == 409
    assert re.search(r'id="w-key-saved"[^>]* checked', stale.content.decode()) is None
    assert secrets.unescrowed() == [k2]


def test_the_wizard_records_the_real_keyring(client, sync_keyring):
    """Against the test keyring: the step records its one key, and a signed-in
    page then shows no escrow notice for it."""
    through(client, "timezone")
    assert secrets.unescrowed() == []
    (key,) = secrets.escrow_keys()
    (record,) = AuditRecord.objects.filter(action="keyring.escrow_confirmed")
    assert record.details == {
        "keys": [{"key_id": key.key_id, "fingerprint": key.fingerprint}]
    }
    assert not leaked_key(sync_keyring, repr(list(AuditRecord.objects.values())))


def leaked_key(directory, text) -> bool:
    """Whether ``text`` holds any key in ``directory``, in any encoding."""
    for path in directory.iterdir():
        key = base64.b64decode(path.read_bytes().strip())
        if any(form in text.encode() for form in encodings(key)):
            return True
    return False


def test_escrow_step_names_an_unusable_keyring(client, sync_keyring):
    """A key file others can read is named on the step (never a server
    error), Continue waits, and Review and finish still opens."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    (path,) = sync_keyring.iterdir()
    path.chmod(0o644)
    page = text(client.get("/setup/escrow/"))
    assert "Sync cannot use its master keys" in page and str(path) in page
    assert "Fix the master key problem above to continue." in page
    refused = client.post("/setup/escrow/", {"key_saved": "yes"})
    assert refused.status_code == 400 and 'href="#w-keyring"' in text(refused)
    assert not AuditRecord.objects.filter(action="keyring.escrow_confirmed").exists()
    assert client.get("/setup/finish/").status_code in (200, 302)
    path.chmod(0o400)
    assert client.post("/setup/escrow/", {"key_saved": "yes"}).status_code == 302


def test_finish_names_an_unusable_keyring_and_waits(client, sync_keyring):
    """A keyring that broke after the escrow step: Review and finish says
    so on the master key row (not "No master key yet") and will not
    finish until it is fixed."""
    through(client, "finish")
    (path,) = sync_keyring.iterdir()
    path.chmod(0o644)
    page = text(client.get("/setup/finish/"))
    assert "Sync cannot use its master keys" in page and str(path) in page
    assert "No master key yet" not in page
    assert "Fix the master key problem above to finish." in page
    refused = client.post("/setup/finish/", {})
    assert refused.status_code == 400 and 'href="#w-keyring"' in text(refused)
    assert not CoreSettings.setup_finished()
    path.chmod(0o400)
    assert client.post("/setup/finish/", {}).status_code == 302
    assert CoreSettings.setup_finished()


def test_a_lost_keyring_is_not_a_new_install(client, settings):
    """Stored credentials but no keyring: the escrow step says the keys
    must be restored (a new key cannot read them), not "no key yet"."""
    through(client, "escrow")
    settings.SYNC_KEYRING_DIR = None
    page = text(client.get("/setup/escrow/"))
    assert "finds no master key" in page and "No master key to save yet" not in page
    assert client.post("/setup/escrow/", {"key_saved": "yes"}).status_code == 400


def test_finish_refuses_a_client_secret_it_cannot_read(client, sync_keyring):
    """The key that sealed the secret was replaced after the provider step:
    Review and finish says so on the provider row and will not finish
    into a closed sign-in; entering the secret again fixes it."""
    through(client, "finish")
    (old,) = sync_keyring.iterdir()
    sync_keyring.chmod(0o700)
    old.unlink()
    keyring.create(sync_keyring)
    client.post("/setup/escrow/", {"key_saved": "yes"})
    page = text(client.get("/setup/finish/"))
    assert "No client secret saved" in page
    # Finish is unavailable before the click, with the reason (UI-R-013).
    assert 'data-unavailable="prerequisite"' in page
    assert "enter its client secret again to finish." in page
    refused = client.post("/setup/finish/", {})
    assert refused.status_code == 400
    assert 'href="#w-provider-secret"' in text(refused)
    assert "Sync cannot read the saved client secret" in text(refused)
    assert not CoreSettings.setup_finished()
    assert client.post("/setup/provider/", GOOGLE_STEP).status_code == 302
    assert client.post("/setup/finish/", {}).status_code == 302


def test_timezone_must_be_a_real_zone(client):
    """Only IANA timezone names are accepted."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    client.post("/setup/escrow/", {"key_saved": "yes"})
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
    run_wizard(WizardClient())
    claim(client, tokens.issue(IDENTITY))
    assert client.get("/setup/administrator/").status_code == 404
    response = client.post(
        "/setup/provider/",
        {**GOOGLE_STEP, "client_id": "new-client", "client_secret": "new-secret"},
    )
    assert response["Location"] == "/setup/finish/"
    assert client.post("/setup/finish/")["Location"] == "/setup/"
    assert IdentityProvider.current().client_id == "new-client"
    assert not SetupToken.objects.exists()


def test_changing_the_client_resets_bindings(client, django_user_model):
    """A new client or provider resets bindings; a new secret alone does not."""
    run_wizard(WizardClient())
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
    run_wizard(WizardClient())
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
    client.post("/setup/escrow/", {"key_saved": "yes"})
    client.post("/setup/timezone/", {"timezone": "UTC"})
    page = client.get("/setup/finish/").content.decode()
    review = page[page.index('class="wizard-review"') :]
    assert "<dt>Sign-in provider</dt>" in review and "<p>Microsoft</p>" in review


def test_finish_does_not_consume_a_replacement_token(client, monkeypatch):
    """A token issued by the host while Finish runs stays usable."""
    from parishkit.sync.setup import views

    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    client.post("/setup/administrator/", {"address": "admin@example.org"})
    client.post("/setup/escrow/", {"key_saved": "yes"})
    client.post("/setup/timezone/", {"timezone": "UTC"})
    replacement = []
    real_finish = tokens.finish

    def racing_finish(request, token):
        replacement.append(tokens.issue(SETUP))
        return real_finish(request, token)

    monkeypatch.setattr(views.tokens, "finish", racing_finish)
    response = client.post("/setup/finish/")
    assert response.status_code == 409
    assert "A newer setup code replaced it" in response.content.decode()
    assert not CoreSettings.setup_finished()
    assert claim(WizardClient(), replacement[0]).status_code == 302


def test_provider_change_rolls_back_if_the_secret_cannot_be_saved(client, monkeypatch):
    """Provider, binding resets and secret commit together or not at all."""
    run_wizard(WizardClient())
    claim(client, tokens.issue(IDENTITY))

    def fail(name, value, **kwargs):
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
    assert b"Setup code" in client.get("/setup/").content


def test_pages_work_once_setup_has_finished(client):
    """After setup the usual sign-in requirement applies."""
    CoreSettings.load().finish_setup()
    assert client.get("/runs/")["Location"].startswith("/sign-in/")


def test_stepper_shows_each_steps_state(client):
    """Done steps link back; the current step is marked; later ones wait."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    page = client.get("/setup/administrator/").content.decode()
    steplist = page[page.index('class="wizard-steplist"') :]
    assert '<a href="/setup/provider/" data-step-link="Sign-in provider">' in steplist
    assert '<span class="wizard-step-state">Done</span>' in steplist
    assert 'data-step-link="First administrator" aria-current="step"' in steplist
    assert (
        'href="/setup/escrow/" data-step-link="Save the master key" '
        'aria-disabled="true"' in steplist
    )
    assert "Opens after step 2" in steplist


# --- the wizard's UI (Sync UI spec, "First-run setup wizard") ----------------


def through(client, last, **provider):
    """Claim a fresh code and complete every step before ``last``."""
    claim(client, tokens.issue(SETUP))
    steps = ["provider", "administrator", "escrow", "timezone"]
    posts = {
        "provider": {**GOOGLE_STEP, **provider},
        "administrator": {"address": "admin@example.org"},
        "escrow": {"key_saved": "yes"},
        "timezone": {"timezone": "America/Chicago"},
    }
    for name in steps[: steps.index(last) if last in steps else len(steps)]:
        assert client.post(f"/setup/{name}/", posts[name]).status_code == 302, name


def test_every_step_has_its_spec_name_and_the_minimal_header(client):
    """The five steps carry the UI spec's names, in the step bar and the
    heading, inside the minimal header with no sidebar."""
    through(client, "finish")
    for name, title in [
        ("provider", "Sign-in provider"),
        ("administrator", "First administrator"),
        ("escrow", "Save the master key"),
        ("timezone", "Time zone and ParishSoft"),
        ("finish", "Review and finish"),
    ]:
        page = text(client.get(f"/setup/{name}/"))
        assert f'<h1 id="wizard-title">{title}</h1>' in page, name
        assert 'class="wizard-top"' in page and 'id="sidebar"' not in page
        assert 'aria-label="Setup progress"' in page
        assert page.count('class="wizard-steplist"') == 2  # wide and narrow


@pytest.mark.parametrize(
    "name, primary",
    [
        ("provider", "Continue to First administrator"),
        ("administrator", "Continue to Save the master key"),
        ("escrow", "Continue to Time zone and ParishSoft"),
        ("timezone", "Continue to Review and finish"),
        ("finish", "Finish setup"),
    ],
)
def test_the_primary_says_where_it_goes(client, name, primary):
    """UI-R-040: "Continue to <next step>", never "Next"; Back on every
    step but the first; an explicit Leave setup."""
    through(client, name)
    page = text(client.get(f"/setup/{name}/"))
    assert f'<span data-label="continue">{primary}</span>' in page
    assert ">Next<" not in page
    assert ("data-back>Back</a>" in page) == (name != "provider")
    assert 'href="/setup/left/" data-leave>Leave setup</a>' in page
    if name != "finish":
        assert "Save and continue" in page


def test_a_revisited_step_continues_to_the_first_unfinished_one(client):
    """From the review, Change then Continue goes straight back to it."""
    through(client, "finish")
    page = text(client.get("/setup/provider/"))
    assert "Continue to Review and finish" in page
    assert client.post("/setup/provider/", GOOGLE_STEP)["Location"] == "/setup/finish/"


def test_the_setup_page_resumes_where_the_browser_left_off(client):
    """UI-R-040: leaving and returning resumes at the first unfinished step."""
    through(client, "escrow")
    assert client.get("/setup/")["Location"] == "/setup/escrow/"
    left = text(client.get("/setup/left/"))
    assert "To carry on from Save the master key" in left
    assert 'href="/setup/"' in left


def test_a_refused_step_marks_each_field_and_sums_up(client):
    """UI-R-015: aria-invalid and a message on the field's reserved line,
    and a summary that links each error to its field."""
    claim(client, tokens.issue(SETUP))
    response = client.post(
        "/setup/provider/", {"kind": "entra", "client_id": "", "tenant_id": "x"}
    )
    assert response.status_code == 400
    page = text(response)
    assert "Fix 3 problems to continue" in page
    for field in ("w-client-id", "w-secret", "w-tenant"):
        assert f'<a href="#{field}" data-error-for="{field}">' in page
        tag = page[page.index(f'id="{field}"') :].split(">", 1)[0]
        assert 'aria-invalid="true"' in tag and f"{field}-error" in tag
    assert "Enter the client ID" in page.split('id="w-client-id-error"')[1]


def test_the_summary_is_drawn_hidden_when_nothing_was_refused(client):
    """The summary exists but is hidden, so it never shifts the form."""
    claim(client, tokens.issue(SETUP))
    page = text(client.get("/setup/provider/"))
    assert "data-error-summary hidden" in page
    assert 'aria-invalid="true"' not in page


def test_the_secret_field_is_masked_and_never_filled(client):
    """UI-R-017: a password field with Show/Hide, opted out of password
    managers, empty even when a secret is saved (which it says)."""
    through(client, "administrator")
    page = text(client.get("/setup/provider/"))
    tag = page[page.index('id="w-secret"') :].split(">", 1)[0]
    for attribute in (
        'type="password"',
        'autocomplete="off"',
        "data-1p-ignore",
        'data-lpignore="true"',
        "data-bwignore",
        'data-form-type="other"',
    ):
        assert attribute in tag, attribute
    assert "value=" not in tag
    assert SECRET not in page
    assert "A client secret is saved" in page
    assert 'data-reveal="w-secret"' in page


def test_the_tenant_field_shows_and_is_sent_only_for_entra(client):
    """UI-R-014: the tenant field is hidden and disabled for Google."""
    claim(client, tokens.issue(SETUP))
    page = text(client.get("/setup/provider/"))
    tag = page[page.index('id="w-tenant"') :].split(">", 1)[0]
    assert " disabled" in tag
    assert '<div class="field" data-provider="entra" hidden>' in page
    client.post(
        "/setup/provider/", {**GOOGLE_STEP, "kind": "entra", "tenant_id": TENANT}
    )
    page = text(client.get("/setup/provider/"))
    tag = page[page.index('id="w-tenant"') :].split(">", 1)[0]
    assert " disabled" not in tag and f'value="{TENANT}"' in tag


def test_the_redirect_address_is_one_field_to_copy(client):
    """The chosen provider's redirect address in a read-only field with
    Copy; the other provider's rides along for the switch."""
    claim(client, tokens.issue(SETUP))
    page = text(client.get("/setup/provider/"))
    tag = page[page.index('id="w-redirect"') :].split(">", 1)[0]
    assert "readonly" in tag
    assert 'value="http://testserver/sign-in/google/callback/"' in tag
    assert 'data-redirect-entra="http://testserver/sign-in/entra/callback/"' in tag
    assert 'data-copy="w-redirect"' in page


def test_the_first_administrator_is_prefilled_when_saved(client):
    """Revisiting the step shows the saved address, so nothing is retyped."""
    through(client, "escrow")
    page = text(client.get("/setup/administrator/"))
    assert 'value="admin@example.org"' in page


def test_the_time_zone_is_a_select_of_zones(client):
    """A <select> of zones, not free text; until saved it is marked for
    the browser's own zone; only the offered zones are accepted."""
    through(client, "timezone")
    page = text(client.get("/setup/timezone/"))
    assert '<select class="select" id="w-tz" name="timezone"' in page
    assert "data-unset" in page
    assert '<option value="America/Chicago">Central (Chicago)</option>' in page
    assert '<option value="Europe/Dublin">Europe/Dublin</option>' in page
    assert 'value="US/Eastern"' not in page and "<datalist" not in page
    for zone in ("US/Eastern", "Mars/Olympus", ""):
        refused = client.post("/setup/timezone/", {"timezone": zone})
        assert refused.status_code == 400
        assert 'href="#w-tz"' in text(refused)
    client.post("/setup/timezone/", {"timezone": "America/Chicago"})
    page = text(client.get("/setup/timezone/"))
    assert "data-unset" not in page
    assert '<option value="America/Chicago" selected>' in page


def test_the_time_zone_step_says_parishsoft_comes_later(client):
    """ParishSoft's connection waits for its module: the step says so in a
    UI-R-022 info notice (the #i-info icon, "Not available in this
    version") rather than offering fields that cannot work. #2219 changes
    this notice into the ParishSoft API key field and Check connection."""
    through(client, "timezone")
    page = text(client.get("/setup/timezone/"))
    assert "<h2>ParishSoft connection</h2>" in page
    notice = info_notice(page, "Not available in this version")
    assert "Check connection" in notice


def test_the_review_shows_every_step_with_a_change_link(client):
    """Review and finish: each step's values, never a secret, each with
    Change."""
    through(client, "finish")
    page = text(client.get("/setup/finish/"))
    for name in ("provider", "administrator", "escrow", "timezone"):
        assert f'<a class="small" href="/setup/{name}/" data-step-link=' in page
    assert "admin@example.org" in page and "Central (Chicago)" in page
    assert CLIENT_ID in page and "Client secret saved" in page
    assert SECRET not in page


def test_finishing_says_so_once_then_offers_sign_in(client):
    """After Finish the setup page says setup is finished, once."""
    through(client, "finish")
    response = client.post("/setup/finish/")
    assert response["Location"] == "/setup/"
    page = text(client.get("/setup/"))
    assert "Setup is finished" in page and "Sign in with Google" in page
    again = text(client.get("/setup/"))
    assert "Sign in with Google" not in again and "Setup code" in again


# --- the master key never reaches the page ------------------------------------


def test_the_master_key_step_never_renders_the_key(client, monkeypatch, tmp_path):
    """The step shows the key's file, ID and fingerprint and the host
    command that prints it, and never the key in any encoding (a test key
    made here, never a real one); nor does the escrow it records. The
    escrow notice on signed-in pages has its own test (test_escrow.py)."""
    import os

    key = os.urandom(32)
    path = tmp_path / "k1.key"
    path.write_bytes(base64.b64encode(key))
    escrow = secrets.EscrowKey("k1", str(path), secrets.fingerprint_of(key))
    monkeypatch.setattr(secrets, "escrow_keys", lambda: [escrow])
    through(client, "escrow")
    pages = [client.get("/setup/escrow/")]
    pages.append(client.post("/setup/escrow/", {}))  # refused: re-rendered
    client.post("/setup/escrow/", {"key_saved": "yes"})
    client.post("/setup/timezone/", {"timezone": "UTC"})
    pages.append(client.get("/setup/finish/"))
    file_text = path.read_bytes()
    # The escrow the step recorded is audited by ID and fingerprint only.
    assert AuditRecord.objects.filter(action="keyring.escrow_confirmed").exists()
    for body in [*(response.content for response in pages), audit_text().encode()]:
        for form in [*encodings(key), file_text]:
            assert form not in body
    page = text(pages[0])
    assert f"<code>{path}</code>" in page and "<code>k1</code>" in page
    assert f"<code>{escrow.fingerprint}</code>" in page
    assert f"sudo cat {path}" in page
    assert "Copy command" in page


def test_the_fingerprint_reveals_nothing_of_the_key():
    """64 bits of the SHA-256, grouped; not the key or a slice of it."""
    key = bytes(range(32))
    fingerprint = secrets.fingerprint_of(key)
    assert fingerprint == " ".join(
        hashlib.sha256(key).hexdigest()[i : i + 4] for i in range(0, 16, 4)
    )
    assert fingerprint.replace(" ", "") not in key.hex()


def test_the_master_key_step_needs_the_tickbox(client, monkeypatch):
    """Continue is rendered unavailable with its reason until "I saved the
    key in our password manager" is ticked; the server refuses without it."""
    key = secrets.EscrowKey("k1", "/etc/parishkit-sync/keys/k1.key", "aaaa bbbb")
    monkeypatch.setattr(secrets, "escrow_keys", lambda: [key])
    through(client, "escrow")
    page = text(client.get("/setup/escrow/"))
    assert 'data-unavailable="prerequisite"' in page
    reason = "Tick “I saved the key in our password manager” to continue."
    assert reason in page.split('id="wizard-status"')[1]
    refused = client.post("/setup/escrow/", {})
    assert refused.status_code == 400
    page = text(refused)
    assert 'href="#w-key-saved"' in page and reason in page
    assert client.post("/setup/escrow/", {"key_saved": "yes"}).status_code == 302
    page = text(client.get("/setup/escrow/"))
    assert "checked" in page[page.index('id="w-key-saved"') :].split(">", 1)[0]
    assert 'data-unavailable="prerequisite"' not in page


# --- the setup code wording and the code-no-longer-works page -----------------


def visible_words(response) -> str:
    """The page's words outside tags and code samples, lower case."""
    import re

    page = text(response)
    page = re.sub(r"<code>.*?</code>", "", page, flags=re.S)
    page = re.sub(r"<[^>]+>", " ", page)
    return " ".join(page.split()).lower()


def test_the_pages_call_it_a_setup_code(client):
    """The person types a code: no page says token or link for it."""
    pages = [client.get("/setup/"), client.post("/setup/", {"code": "wrong"})]
    through(client, "finish")
    pages += [client.get(f"/setup/{name}/") for name in ("provider", "finish")]
    pages += [client.get("/setup/left/"), WizardClient().get("/runs/")]
    for response in pages:
        words = visible_words(response)
        assert "token" not in words and "setup link" not in words, words


def test_the_code_page_names_the_command_that_shows_the_code(client):
    """The installer names it too (``host.install_start``), and shows no code."""
    page = " ".join(text(client.get("/setup/")).split())
    shows = "that <code>sudo parishkit-sync setup</code> shows on the server."
    assert f"Enter the setup code {shows}" in page
    empty = text(client.post("/setup/", {"code": ""}))
    assert "Enter the setup code that was shown on the server." in empty
    # The page of every other address says the same, and no command without sudo.
    other = text(client.get("/"))
    assert "the code that <code>sudo parishkit-sync setup</code> shows" in other
    assert "<code>parishkit-sync" not in other
    # The installer tries the one address and gives the other, before any setup
    # (``HEALTH_PAGE`` and ``SETUP_PAGE`` of the host tools' ``paths``).
    for where in ("/health", "/setup/"):
        assert client.get(where).status_code == 200


def test_the_entra_provider_step_no_longer_asks_for_the_auth_time_claim(client):
    """Reveal needs no fresh sign-in (SEC-R-001), so the wizard no longer
    asks for Entra's optional auth_time claim."""
    claim(client, tokens.issue(SETUP))
    page = text(client.get("/setup/provider/"))
    assert "auth_time" not in page and 'id="w-claim-help"' not in page


def test_a_replaced_code_says_it_no_longer_works(client):
    """A browser whose code host recovery replaced is told so, with what to
    do; the next visit shows the code form again."""
    claim(client, tokens.issue(SETUP))
    tokens.issue(SETUP)
    assert client.get("/setup/provider/")["Location"] == "/setup/"
    page = text(client.get("/setup/"))
    assert "This setup code no longer works" in page
    assert "A newer setup code replaced it" in page
    assert "<code>sudo parishkit-sync recover setup-token</code>" in page
    assert 'name="code"' in text(client.get("/setup/"))


def test_a_code_ended_by_finishing_says_so(client):
    """A claim whose code was ended when setup finished elsewhere."""
    claim(client, tokens.issue(SETUP))
    SetupToken.objects.all().delete()
    CoreSettings.load().finish_setup()
    page = text(client.get("/setup/"))
    assert "This setup code no longer works" in page
    assert "Setup was finished, which ended its code" in page


def test_the_code_form_marks_the_field(client):
    """UI-R-015 on the code page: an empty or wrong code is marked at the
    field and in the summary."""
    tokens.issue(SETUP)
    for code, words in [("", "Enter the setup code"), ("wrong", "doesn't work")]:
        page = text(claim(client, code))
        assert 'aria-invalid="true"' in page[page.index('id="w-code"') :].split(">")[0]
        assert '<a href="#w-code" data-error-for="w-code">' in page
        assert words in page


# --- maintenance (core spec, "Maintenance barrier") ---------------------------


@pytest.mark.parametrize("name", ["provider", "administrator", "timezone", "finish"])
def test_setup_saves_wait_for_an_update(client, settings, tmp_path, name):
    """Setup saves are configuration, so the barrier refuses them; the
    pages still show, with the update notice."""
    through(client, name)
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    before = audit_text()
    posts = {
        "provider": {**GOOGLE_STEP, "client_id": "another", "client_secret": "s"},
        "administrator": {"address": "second@example.org"},
        "timezone": {"timezone": "Europe/Dublin"},
        "finish": {},
    }
    response = client.post(f"/setup/{name}/", posts[name])
    assert response.status_code == 503
    refusal = "Changes are paused while Sync is being updated or repaired"
    assert refusal in text(response)
    assert audit_text() == before
    assert not CoreSettings.setup_finished()
    shown = text(client.get(f"/setup/{name}/"))
    assert "Sync is being updated or repaired. Changes" in shown
    assert 'data-maintenance="' in shown


# --- a refused step keeps what was submitted (UI-R-015) ------------------------


def field_tag(page: str, field_id: str) -> str:
    """The opening tag of the element with ``field_id``."""
    return page[page.index(f'id="{field_id}"') :].split(">", 1)[0]


@pytest.mark.parametrize(
    "fields, marked",
    [
        ({"tenant_id": "not-a-tenant", "client_secret": SECRET}, "w-tenant"),
        ({"tenant_id": TENANT, "client_secret": ""}, "w-secret"),
    ],
    ids=["bad-tenant", "blank-secret"],
)
def test_a_refused_provider_step_shows_what_was_submitted(client, fields, marked):
    """First-run Entra refused: Entra stays chosen, the client ID and the
    tenant stay as typed, and the tenant field is shown and sent, so the
    summary's link reaches a visible field. The secret is never echoed."""
    claim(client, tokens.issue(SETUP))
    response = client.post(
        "/setup/provider/", {"kind": "entra", "client_id": "typed-client", **fields}
    )
    assert response.status_code == 400
    page = text(response)
    assert "checked" in field_tag(page, "w-kind-entra")
    assert "checked" not in field_tag(page, "w-kind-google")
    assert 'value="typed-client"' in field_tag(page, "w-client-id")
    tenant = field_tag(page, "w-tenant")
    assert " disabled" not in tenant
    assert f'value="{fields["tenant_id"]}"' in tenant
    assert '<div class="field" data-provider="entra">' in page
    assert 'aria-invalid="true"' in field_tag(page, marked)
    assert f'href="#{marked}"' in page
    assert "value=" not in field_tag(page, "w-secret") and SECRET not in page
    assert "data-wizard-form data-unsaved" in page


def test_a_refused_step_keeps_the_typed_address_and_zone(client):
    """The administrator and time zone steps show the refused submission."""
    through(client, "timezone")
    page = text(client.post("/setup/administrator/", {"address": "not an address"}))
    assert 'value="not an address"' in field_tag(page, "w-admin")
    page = text(client.post("/setup/timezone/", {"timezone": "Mars/Olympus"}))
    assert "data-unset" not in field_tag(page, "w-tz")
    assert " selected" not in page.split('id="w-tz"')[1].split("</select>")[0]


# --- a new code keeps the saved time zone ----------------------------------------


def test_a_new_code_prefills_the_saved_time_zone(client):
    """ "Unset" means no zone was ever saved, not that this code's wizard
    has not reached the step: after a new code, the saved zone is shown
    and the select is not marked for the browser's zone."""
    through(client, "finish")  # saves America/Chicago
    other = WizardClient()
    claim(other, tokens.issue(SETUP))
    other.post("/setup/provider/", GOOGLE_STEP)
    other.post("/setup/administrator/", {"address": "admin@example.org"})
    other.post("/setup/escrow/", {"key_saved": "yes"})
    page = text(other.get("/setup/timezone/"))
    assert "data-unset" not in field_tag(page, "w-tz")
    assert '<option value="America/Chicago" selected>' in page


def test_no_saved_zone_is_unset_and_shows_utc():
    """Nothing saved: the model reads UTC, and the step marks the select."""
    settings = CoreSettings.load()
    assert settings.timezone == "" and settings.zone == "UTC"


# --- the step bar --------------------------------------------------------------


def test_step_bar_tips_anchor_by_halves():
    """Tips start at the left in the first half and end at the right in the
    last half; an odd count's middle tip is centred. So a recovery code's
    two steps anchor one each way, not both at the right."""
    from parishkit.sync.setup.views import tip_side

    assert [tip_side(n, 2) for n in (1, 2)] == ["start", "end"]
    assert [tip_side(n, 5) for n in range(1, 6)] == ["start", "start", "", "end", "end"]


# --- the first administrator is set, not added ----------------------------------


def allowlisted():
    """The allowlisted addresses."""
    return sorted(AllowlistEntry.objects.values_list("address", flat=True))


def test_changing_the_first_administrator_replaces_it(client):
    """Back (or Change) and a new address: only the new one is allowlisted,
    and the removal is audited."""
    through(client, "escrow")
    assert allowlisted() == ["admin@example.org"]
    client.post("/setup/administrator/", {"address": "Second@Example.org"})
    assert allowlisted() == ["second@example.org"]
    assert AuditRecord.objects.filter(
        action="allowlist.remove", target="admin@example.org"
    ).exists()
    client.post("/setup/administrator/", {"address": "second@example.org"})
    assert allowlisted() == ["second@example.org"]


def test_recovery_added_and_bound_entries_survive(client, django_user_model):
    """Only the entry the wizard added is replaced: one added by host
    recovery, or one already bound to an account, stays."""
    from django.core.management import call_command

    call_command("recover", "add", "rescue@example.org", stdout=None)
    user = django_user_model.objects.create(username="sync-bound")
    AllowlistEntry.objects.create(
        address="bound@example.org",
        issuer="https://accounts.google.com",
        subject="s",
        user=user,
        added_by="setup wizard",
    )
    through(client, "escrow")
    client.post("/setup/administrator/", {"address": "other@example.org"})
    assert allowlisted() == [
        "bound@example.org",
        "other@example.org",
        "rescue@example.org",
    ]
    # Setting it to an address already on the list drops only the wizard's.
    client.post("/setup/administrator/", {"address": "rescue@example.org"})
    assert allowlisted() == ["bound@example.org", "rescue@example.org"]


# --- the setup pages' passive state read ------------------------------------------


def test_setup_pages_read_their_own_passive_state(client, settings, tmp_path):
    """Setup pages carry /setup/state, which reports the barrier and setup
    to anyone without a session, and changes no session (UI-S-003)."""
    through(client, "administrator")
    page = text(client.get("/setup/administrator/"))
    assert 'data-state-url="/setup/state"' in page
    assert 'data-state-url="/setup/state"' in text(WizardClient().get("/runs/"))
    anonymous = WizardClient()
    passive = {"X-ParishKit-Read": "passive"}
    answer = anonymous.get("/setup/state", headers=passive)
    assert answer.status_code == 200
    assert answer.json() == {"maintenance": None, "setup_finished": False}
    assert settings.SESSION_COOKIE_NAME not in answer.cookies
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    before = client.session.session_key
    assert client.get("/setup/state", headers=passive).json()["maintenance"] == {
        "refusal": "Changes are paused while Sync is being updated or repaired "
        "(Updating to 1.4.0).",
        "message": "Sync is being updated or repaired. "
        "Changes are paused until that is finished.",
        "reason": "Updating to 1.4.0",
    }
    assert client.session.session_key == before


# --- out of date: another tab saved the step (UI-R-004) ---------------------------

STALE = "This page is out of date"


def opened(client, name):
    """The revision step ``name``'s page carries when opened now."""
    return revision_on(client.get(f"/setup/{name}/"))


def test_a_stale_administrator_form_is_refused_and_keeps_the_entry(client):
    """Tab A opens the step; tab B (same claim) saves another address; tab
    A's save is refused, nothing changes, and A's address is kept for it to
    save again, which then goes through."""
    through(client, "escrow")
    old = opened(client, "administrator")
    client.post("/setup/administrator/", {"address": "second@example.org"})
    records = AuditRecord.objects.count()
    response = client.post(
        "/setup/administrator/", {"address": "tab-a@example.org", "revision": old}
    )
    assert response.status_code == 409
    page = text(response)
    assert STALE in page
    assert "First administrator was changed in another tab" in page
    assert 'value="tab-a@example.org"' in page
    assert "data-unsaved" in page
    assert allowlisted() == ["second@example.org"]
    assert AuditRecord.objects.count() == records
    # Saving again from the refreshed page replaces it deliberately.
    again = {"address": "tab-a@example.org", "revision": revision_on(response)}
    assert client.post("/setup/administrator/", again).status_code == 302
    assert allowlisted() == ["tab-a@example.org"]


def test_a_stale_provider_form_is_refused_and_never_echoes_the_secret(client):
    """Tab B changed the client ID after tab A opened the provider step:
    A's save is refused, the provider and secret are unchanged, and A's
    values (never its secret) are kept."""
    claim(client, tokens.issue(SETUP))
    client.post("/setup/provider/", GOOGLE_STEP)
    old = opened(client, "provider")
    tab_b = {**GOOGLE_STEP, "client_id": "tab-b", "client_secret": "tab-b-secret"}
    assert client.post("/setup/provider/", tab_b).status_code == 302
    response = client.post(
        "/setup/provider/",
        {
            "kind": "entra",
            "client_id": "tab-a",
            "tenant_id": TENANT,
            "client_secret": "typed-in-tab-a",
            "revision": old,
        },
    )
    assert response.status_code == 409
    page = text(response)
    assert STALE in page and "enter the client secret again" in page
    assert 'value="tab-a"' in page and f'value="{TENANT}"' in page
    assert 'id="w-kind-entra" name="kind" value="entra" checked' in page
    assert "typed-in-tab-a" not in page and "tab-b-secret" not in page
    provider = IdentityProvider.current()
    assert (provider.kind, provider.client_id) == ("google", "tab-b")
    assert secrets.get(IdentityProvider.CLIENT_SECRET) == "tab-b-secret"
    assert "typed-in-tab-a" not in audit_text()


def test_a_step_form_without_its_revision_is_refused(client):
    """A save that does not say what it was based on cannot be checked,
    so it is refused the same way."""
    through(client, "finish")
    response = client.post(
        "/setup/timezone/", {"timezone": "America/Denver", "revision": ""}
    )
    assert response.status_code == 409
    assert CoreSettings.load().timezone == "America/Chicago"


def test_a_stale_review_does_not_finish(client):
    """A setting changed after the review opened: Finish is refused, the
    review shows the current settings, and the code still works."""
    through(client, "finish")
    old = opened(client, "finish")
    client.post("/setup/timezone/", {"timezone": "America/Denver"})
    response = client.post("/setup/finish/", {"revision": old})
    assert response.status_code == 409
    page = text(response)
    assert STALE in page and "setup did not finish" in page
    assert "Mountain (Denver)" in page
    assert "data-unsaved" not in page
    assert not CoreSettings.setup_finished()
    assert client.post("/setup/finish/")["Location"] == "/setup/"
    assert CoreSettings.setup_finished()
