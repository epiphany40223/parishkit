"""Each administrator's light/dark appearance, stored on their account."""

import pytest
from django.test import Client

from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.audit.models import AuditRecord

pytestmark = pytest.mark.django_db


def entry():
    """The signed-in administrator's allowlist entry."""
    return AllowlistEntry.objects.get()


def test_default_is_device_with_no_attribute(signed_in):
    """New administrators follow the device; the page has no data-theme."""
    assert entry().appearance == "device"
    page = signed_in.get("/runs/").content.decode()
    assert '<html lang="en">' in page and "data-theme" not in page


@pytest.mark.parametrize("value", ["light", "dark"])
def test_light_and_dark_render_the_attribute(signed_in, value):
    """A saved choice is rendered on the server, on every page."""
    response = signed_in.post("/account/appearance/", {"appearance": value})
    assert response.status_code == 200
    assert response.json() == {"appearance": value}
    assert f'<html lang="en" data-theme="{value}">' in (
        signed_in.get("/about/").content.decode()
    )
    record = AuditRecord.objects.first()
    assert (record.action, record.details) == ("appearance.set", {"appearance": value})


def test_device_removes_the_attribute(signed_in):
    """Going back to device drops the attribute."""
    signed_in.post("/account/appearance/", {"appearance": "dark"})
    signed_in.post("/account/appearance/", {"appearance": "device"})
    assert "data-theme" not in signed_in.get("/runs/").content.decode()


@pytest.mark.parametrize("value", ["", "blue", "DARK", None])
def test_invalid_value_is_refused(signed_in, value):
    """Only device, light and dark are accepted; nothing is saved otherwise."""
    data = {} if value is None else {"appearance": value}
    response = signed_in.post("/account/appearance/", data)
    assert response.status_code == 400
    assert "error" in response.json()
    assert entry().appearance == "device"


def test_anonymous_request_is_refused(client):
    """Signed out: a 403 status for the in-place caller, not a redirect."""
    response = client.post("/account/appearance/", {"appearance": "dark"})
    assert response.status_code == 403
    assert "error" in response.json()


def test_missing_csrf_token_is_refused(signed_in):
    """The endpoint is CSRF-protected like every other change."""
    checked = Client(enforce_csrf_checks=True)
    checked.cookies = signed_in.cookies
    response = checked.post("/account/appearance/", {"appearance": "dark"})
    assert response.status_code == 403
    # Django's CSRF refusal (Sync's "out of date" page, UI-R-004), not the
    # view's own signed-out JSON answer.
    assert response.reason_phrase == "Forbidden"
    assert "This page is out of date" in response.content.decode()
    assert entry().appearance == "device"
    # The same session with its token is accepted.
    token = checked.get("/runs/").cookies["pk_sync_csrf"].value
    ok = checked.post(
        "/account/appearance/", {"appearance": "dark", "csrfmiddlewaretoken": token}
    )
    assert ok.status_code == 200


def test_refused_during_maintenance(signed_in, settings, tmp_path):
    """The maintenance barrier refuses it, like other settings changes."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.touch()
    response = signed_in.post("/account/appearance/", {"appearance": "dark"})
    assert response.status_code == 503
    assert entry().appearance == "device"


def test_get_is_not_allowed(signed_in):
    """Only POST changes it."""
    assert signed_in.get("/account/appearance/").status_code == 405


def test_signed_out_pages_have_no_attribute(client):
    """Anonymous pages follow the device."""
    assert "data-theme" not in client.get("/sign-in/").content.decode()
