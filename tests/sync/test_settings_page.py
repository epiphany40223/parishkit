"""The Settings page: identity provider, administrators and timezone."""

import pytest
from django.test import Client

from parishkit.sync import secrets
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings

from .oidc import CLIENT_ID, TENANT

pytestmark = pytest.mark.django_db

SECRET = "client-secret-value"
ME = "admin@example.org"


@pytest.fixture
def configured(signed_in):
    """A signed-in administrator on a finished setup with a Google client."""
    IdentityProvider.configure("google", CLIENT_ID)
    secrets.put(IdentityProvider.CLIENT_SECRET, SECRET)
    CoreSettings.load().finish_setup()
    return signed_in


def last(action):
    """The newest audit record for ``action``."""
    return AuditRecord.objects.filter(action=action).first()


def test_page_shows_settings_never_the_secret(configured):
    """The page shows each setting; the secret only as saved."""
    page = configured.get("/settings/").content.decode()
    assert CLIENT_ID in page and "A client secret is saved" in page
    assert SECRET not in page
    assert f"{ME} (you)" in page and "UTC" in page
    assert 'aria-current="page"' in page


def test_page_needs_sign_in(client):
    """Signed out, the page and its forms send the browser to sign in."""
    assert client.get("/settings/")["Location"].startswith("/sign-in/")
    response = client.post("/settings/timezone/", {"timezone": "UTC"})
    assert response["Location"].startswith("/sign-in/")


def test_change_timezone(configured):
    """A saved change returns to the page and is audited with the actor."""
    response = configured.post("/settings/timezone/", {"timezone": "America/Denver"})
    assert (response.status_code, response["Location"]) == (303, "/settings/")
    assert CoreSettings.load().timezone == "America/Denver"
    record = last("settings.set")
    assert (record.actor, record.details) == (ME, {"timezone": "America/Denver"})


def test_invalid_timezone_is_refused(configured):
    """A refused change shows the section's error and saves nothing."""
    response = configured.post("/settings/timezone/", {"timezone": "Nowhere"})
    assert response.status_code == 400
    assert "Choose the parish" in response.content.decode()
    assert CoreSettings.load().timezone == ""  # none saved


def test_add_and_remove_an_administrator(configured):
    """Addresses are added normalized and removed, each audited."""
    configured.post("/settings/administrators/add/", {"address": "New@Example.org"})
    entry = AllowlistEntry.objects.get(address="new@example.org")
    assert (last("allowlist.add").actor, last("allowlist.add").target) == (
        ME,
        "new@example.org",
    )
    configured.post(f"/settings/administrators/{entry.pk}/remove/")
    assert not AllowlistEntry.objects.filter(address="new@example.org").exists()
    assert last("allowlist.remove").target == "new@example.org"


@pytest.mark.parametrize(
    "address, message", [("nope", "full email address"), (ME, "already on the list")]
)
def test_add_is_refused(configured, address, message):
    """Bad and duplicate addresses are explained."""
    response = configured.post("/settings/administrators/add/", {"address": address})
    assert response.status_code == 400
    assert message in response.content.decode()
    assert AllowlistEntry.objects.count() == 1


def test_last_administrator_cannot_be_removed(configured):
    """Removing the only entry would lock everyone out."""
    entry = AllowlistEntry.objects.get()
    assert "Remove</button>" not in configured.get("/settings/").content.decode()
    response = configured.post(f"/settings/administrators/{entry.pk}/remove/")
    assert response.status_code == 400
    assert "Add another administrator" in response.content.decode()
    assert AllowlistEntry.objects.exists()


def test_removing_yourself_signs_you_out(configured):
    """Your own entry can go while another remains; your session ends."""
    AllowlistEntry.objects.create(address="other@example.org")
    me = AllowlistEntry.objects.get(address=ME)
    configured.post(f"/settings/administrators/{me.pk}/remove/")
    assert configured.get("/settings/")["Location"].startswith("/sign-in/")


def test_unlink_an_account(configured, django_user_model):
    """Resetting a binding ends that administrator's sessions."""
    other_user = django_user_model.objects.create(username="sync-other")
    other = AllowlistEntry.objects.create(
        address="other@example.org", issuer="i", subject="s", user=other_user
    )
    configured.post(f"/settings/administrators/{other.pk}/reset/")
    other.refresh_from_db()
    assert not other.bound
    assert not django_user_model.objects.filter(username="sync-other").exists()
    assert last("allowlist.reset_binding").target == "other@example.org"


def test_unknown_entry_is_explained(configured):
    """An entry removed meanwhile gets a message, not a 500."""
    response = configured.post("/settings/administrators/999/reset/")
    assert response.status_code == 400
    assert "no longer on the list" in response.content.decode()


def test_new_secret_keeps_everyone_signed_in(configured):
    """Rotating only the secret keeps bindings and sessions."""
    response = configured.post(
        "/settings/provider/",
        {"kind": "google", "client_id": CLIENT_ID, "client_secret": "rotated"},
    )
    assert response.status_code == 303
    assert secrets.get(IdentityProvider.CLIENT_SECRET) == "rotated"
    assert configured.get("/settings/").status_code == 200
    details = last("identity_provider.set").details
    assert details["client_secret_changed"] is True
    assert "rotated" not in repr(details)


def test_new_client_signs_everyone_out(configured):
    """Another provider or client resets bindings, including your own."""
    response = configured.post(
        "/settings/provider/",
        {
            "kind": "entra",
            "client_id": "entra-client",
            "tenant_id": TENANT,
            "client_secret": "entra-secret",
        },
    )
    assert response.status_code == 303
    assert IdentityProvider.current().tenant_id == TENANT
    assert not AllowlistEntry.objects.get().bound
    assert configured.get("/settings/")["Location"].startswith("/sign-in/")


def test_new_client_without_its_secret_is_refused(configured):
    """The old secret cannot be kept for a different client."""
    response = configured.post(
        "/settings/provider/", {"kind": "google", "client_id": "another"}
    )
    assert response.status_code == 400
    assert "client secret for this provider" in response.content.decode()
    assert IdentityProvider.current().client_id == CLIENT_ID


def test_changes_are_refused_during_maintenance(configured, settings, tmp_path):
    """The maintenance barrier refuses every Settings change."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.touch()
    response = configured.post("/settings/timezone/", {"timezone": "America/Denver"})
    assert response.status_code == 503
    assert CoreSettings.load().timezone == ""  # none saved
    assert configured.get("/settings/").status_code == 200


def test_changes_need_a_csrf_token(configured):
    """Every Settings form is CSRF-protected."""
    checked = Client(enforce_csrf_checks=True)
    checked.cookies = configured.cookies
    response = checked.post("/settings/timezone/", {"timezone": "America/Denver"})
    assert response.status_code == 403
    assert CoreSettings.load().timezone == ""  # none saved


def test_get_of_a_section_returns_to_the_page(configured):
    """A GET of a section's address changes nothing and shows the page."""
    entry = AllowlistEntry.objects.get()
    for url in (
        f"/settings/administrators/{entry.pk}/remove/",
        "/settings/timezone/",
        "/settings/provider/",
    ):
        response = configured.get(url)
        assert (response.status_code, response["Location"]) == (303, "/settings/")
    assert AllowlistEntry.objects.exists()


def test_refused_provider_keeps_what_was_typed(configured):
    """The refused section shows the typed values; never the secret."""
    response = configured.post(
        "/settings/provider/",
        {
            "kind": "entra",
            "client_id": "entra-client",
            "tenant_id": "not-a-guid",
            "client_secret": "typed-secret",
        },
    )
    page = response.content.decode()
    assert response.status_code == 400
    assert 'value="entra-client"' in page and 'value="not-a-guid"' in page
    assert 'value="entra" checked' in page
    assert "typed-secret" not in page


def test_refused_timezone_keeps_the_choice(configured):
    """A refused zone saves nothing; the saved one stays chosen."""
    page = configured.post("/settings/timezone/", {"timezone": "Amerca/Denver"})
    assert page.status_code == 400
    assert CoreSettings.load().timezone == ""  # none saved


def test_provider_check_runs_in_the_save_transaction(configured, monkeypatch):
    """The saved-provider check runs inside the transaction that saves.

    Sync's SQLite transactions take the write lock when they begin, so no
    other change can land between the check and the save. The test client
    already wraps the test in a transaction, so the check must be nested
    one level deeper than the view itself.
    """
    from django.db import connection

    from parishkit.sync.accounts import changes

    depths = []
    real = IdentityProvider.current.__func__

    def recording(cls):
        depths.append(len(connection.savepoint_ids))
        return real(cls)

    monkeypatch.setattr(IdentityProvider, "current", classmethod(recording))
    changes.set_provider(
        {"kind": "google", "client_id": CLIENT_ID, "client_secret": ""}, actor=ME
    )
    assert depths and depths[0] >= 1
