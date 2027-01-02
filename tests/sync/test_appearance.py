"""Each administrator's appearance (UI-V-001 to UI-V-003), stored on their
account, and the sidebar foot that holds the switch and the account."""

import re

import pytest
from django.test import Client

from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.audit.models import AuditRecord

from .lines import parts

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
    """A saved choice answers 204 (UI spec, "Appearance": never a redirect)
    and is rendered on the server, on every page (UI-V-002)."""
    response = signed_in.post("/account/appearance/", {"appearance": value})
    assert response.status_code == 204
    assert response.content == b""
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


SCRIPT = {"X-ParishKit-Inplace": "1"}


def test_anonymous_request_gets_the_shared_signed_out_answer(client):
    """Signed out: the page's script gets 401 signed_out (UI-S-003), as for
    every other in-place request; a plain POST is sent to sign in."""
    response = client.post(
        "/account/appearance/", {"appearance": "dark"}, headers=SCRIPT
    )
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"
    plain = client.post("/account/appearance/", {"appearance": "dark"})
    assert plain.status_code == 302 and plain["Location"].startswith("/sign-in/")


def test_a_save_after_idle_expiry_gets_signed_out(signed_in, monkeypatch):
    """The session ended by idle time while the CSRF cookie and token are
    still valid: the answer is 401 signed_out, not a 403 or a redirect, and
    nothing is saved."""
    from parishkit.sync.accounts import sessions

    at = signed_in.session[sessions.SIGNED_IN_AT]
    monkeypatch.setattr(sessions, "now", lambda: at + 61 * 60)
    response = signed_in.post(
        "/account/appearance/", {"appearance": "dark"}, headers=SCRIPT
    )
    assert response.status_code == 401
    assert response.json() == {
        "error": "signed_out",
        "message": "Your session ended. Sign in again to continue.",
    }
    assert entry().appearance == "device"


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
    assert ok.status_code == 204


def test_saved_during_maintenance(signed_in, settings, tmp_path, fixture_urls):
    """Like sign-in and Sign out, the switch keeps working while an update
    installs, because a display preference is not configuration (core
    spec, "Maintenance barrier"); a change to anything else is still
    refused with 503 at the same moment."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.touch()
    response = signed_in.post("/account/appearance/", {"appearance": "dark"})
    assert response.status_code == 204
    assert entry().appearance == "dark"
    refused = signed_in.post("/fixture/plain/", {"note": "x"})
    assert refused.status_code == 503


def test_the_switch_is_in_the_sidebar_foot(signed_in):
    """Sync UI spec, "Shell": after the navigation, a three-way radio group
    (UI-V-001) with icons and accessible names, saved in place by sync.js
    (data-appearance, with its reserved status line), exempt from the
    maintenance lock, with the stored choice checked."""
    signed_in.post("/account/appearance/", {"appearance": "dark"})
    page = signed_in.get("/runs/").content.decode()
    foot = page[page.index("</nav>") : page.index("</aside>")]
    assert re.search(
        r'<form class="appearance" data-appearance data-maintenance-exempt '
        r'method="post" autocomplete="off" action="/account/appearance/">',
        foot,
    )
    assert "<legend>Appearance</legend>" in foot
    radios = re.findall(
        r'<input type="radio" name="appearance" value="(\w+)"( checked)?>', foot
    )
    assert radios == [("light", ""), ("dark", " checked"), ("device", "")]
    for icon, name in (
        ("sun", "Light"),
        ("moon", "Dark"),
        ("monitor", "Match this device"),
    ):
        assert f'#i-{icon}"' in foot
        assert f'<span class="visually-hidden">{name}</span>' in foot
    assert (
        '<p class="status-line" id="appearance-status" data-appearance-status'
        f" data-line-parts>{parts('appearance-status')}</p>"
    ) in foot


def test_the_account_and_sign_out_are_in_the_sidebar_foot(signed_in):
    """The signed-in account (its address, an avatar initial) and Sign out, a
    CSRF-protected POST that also keeps working during maintenance."""
    page = signed_in.get("/runs/").content.decode()
    foot = page[page.index("</nav>") : page.index("</aside>")]
    assert '<span class="avatar" aria-hidden="true">A</span>' in foot
    assert '<span class="account-name">admin@example.org</span>' in foot
    assert re.search(
        r'<form class="account-signout" method="post" autocomplete="off" '
        r'action="/sign-out/" '
        r"data-maintenance-exempt data-fresh-csrf>.*csrfmiddlewaretoken.*#i-signout.*"
        r"Sign out</button></form>",
        foot,
    )
    # The foot is the signed-in shell's: a signed-out page has none.
    assert "data-appearance" not in Client().get("/sign-in/").content.decode()


def test_get_is_not_allowed(signed_in):
    """Only POST changes it."""
    assert signed_in.get("/account/appearance/").status_code == 405


def test_signed_out_pages_have_no_attribute(client):
    """Anonymous pages follow the device."""
    assert "data-theme" not in client.get("/sign-in/").content.decode()
