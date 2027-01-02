"""Mandatory escrow (#2213 slice 4): escrow recorded per key, and the notice.

Credentials spec, "Master key"; Sync UI spec, "Sync's layer" (the escrow
notice). Rules cited: UI-R-004 (out-of-date forms), UI-R-010 (in place),
UI-R-011 (no layout shift: the region keeps its height, see the browser
test), UI-R-013 (unavailable with a reason), UI-R-015 (field errors),
UI-R-022 (status notices) and UI-S-004 (secrets are never shown back).
"""

import base64
import html
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from io import StringIO
from urllib.parse import unquote

import pytest
from django.core.management import call_command
from django.test import Client

from parishkit.sync import secrets
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core import escrow
from parishkit.sync.secrets import keyring

from .leaks import encodings

pytestmark = [pytest.mark.django_db, pytest.mark.escrow_unconfirmed]

INPLACE = {"X-ParishKit-Inplace": "1", "X-ParishKit-Region": escrow.REGION}
TITLE = "Save the master key in the password manager"
# A time after the fixture key's, so a second key sorts newest.
LATER = datetime(2099, 1, 1, tzinfo=UTC)


def text(response) -> str:
    """A response's page as text, entities decoded."""
    return html.unescape(response.content.decode())


class Region(HTMLParser):
    """Collects the escrow region's inner HTML by following its div nesting."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        """Enter the region, or go one div deeper inside it."""
        if self.depth:
            self.parts.append(self.get_starttag_text())
            self.depth += tag == "div"
        elif tag == "div" and ("id", "escrow-region") in attrs:
            self.depth = 1

    def handle_endtag(self, tag):
        """Leave a div, or the region itself."""
        if self.depth:
            self.depth -= tag == "div"
            if self.depth:
                self.parts.append(f"</{tag}>")

    def handle_startendtag(self, tag, attrs):
        """A self-closing tag (the icons' ``<use/>``) inside the region."""
        if self.depth:
            self.parts.append(self.get_starttag_text())

    def handle_data(self, data):
        """Text inside the region."""
        if self.depth:
            self.parts.append(data)


def notice(page: str) -> str:
    """The escrow region's inner HTML in ``page``, or "" when it is not there."""
    parser = Region()
    parser.feed(page)
    return "".join(parser.parts)


def shown_keys(page: str) -> list[str]:
    """The hidden ``key`` values the notice's form carries."""
    return re.findall(r'<input type="hidden" name="key" value="([^"]+)">', page)


def confirm(client, page=None, *, ticked=True, keys=None, headers=INPLACE):
    """Post the notice's form as the page would: its keys, and the tickbox."""
    if keys is None:
        keys = shown_keys(text(page or client.get("/")))
    data = {"key": keys, **({"key_saved": "yes"} if ticked else {})}
    return client.post("/escrow/confirm/", data, headers=headers)


# --- the store: escrow per key ID --------------------------------------------


def test_a_key_without_a_confirmation_is_unescrowed(sync_keyring):
    """The fixture's key has no confirmation yet (as on an install that
    finished setup before this slice); confirming records it."""
    keys = secrets.escrow_keys()
    assert secrets.unescrowed() == keys and len(keys) == 1
    secrets.confirm_escrow(keys, actor="admin@example.org")
    assert secrets.unescrowed() == []


def test_a_replaced_key_file_asks_again(monkeypatch):
    """Escrow is for a key ID AND its fingerprint: a key file replaced under
    the same ID is unconfirmed again."""
    (key,) = secrets.escrow_keys()
    secrets.confirm_escrow([key], actor="a")
    replaced = secrets.EscrowKey(key.key_id, key.path, "0000 0000 0000 0000")
    monkeypatch.setattr(secrets, "escrow_keys", lambda: [replaced])
    assert secrets.unescrowed() == [replaced]
    secrets.confirm_escrow([replaced], actor="b")
    assert secrets.unescrowed() == []


def test_a_key_added_later_asks_on_its_own(sync_keyring):
    """A key added on the host after the first was confirmed: only it is
    unescrowed (escrow is per key, not "the keyring")."""
    secrets.confirm_escrow(secrets.escrow_keys(), actor="a")
    added = keyring.create(sync_keyring, LATER)
    (pending,) = secrets.unescrowed()
    assert (pending.key_id, pending.fingerprint) == (added.id, added.fingerprint)


def test_no_key_or_an_unusable_keyring_is_not_this_notice(settings, sync_keyring):
    """No key, or a keyring Sync cannot use, is reported by the escrow step
    and the Credentials page; ``unescrowed`` says [] rather than failing."""
    (path,) = sync_keyring.iterdir()
    path.chmod(0o644)
    try:
        assert secrets.unescrowed() == []
    finally:
        path.chmod(0o400)
    settings.SYNC_KEYRING_DIR = None
    assert secrets.unescrowed() == []


def test_one_audit_record_names_keys_by_id_and_fingerprint_only(sync_keyring):
    """``confirm_escrow`` writes one ``keyring.escrow_confirmed`` record with
    each key's ID and fingerprint, and never the key in any encoding."""
    added = keyring.create(sync_keyring, LATER)
    keys = secrets.escrow_keys()
    secrets.confirm_escrow(keys, actor="admin@example.org")
    (record,) = AuditRecord.objects.filter(action="keyring.escrow_confirmed")
    assert record.actor == "admin@example.org"
    assert record.details == {
        "keys": [{"key_id": k.key_id, "fingerprint": k.fingerprint} for k in keys]
    }
    assert added.id in [k.key_id for k in keys]
    assert not leaked(sync_keyring, repr(list(AuditRecord.objects.values())))


def test_confirming_nothing_records_nothing():
    """An empty list is no confirmation (and no audit record)."""
    secrets.confirm_escrow([], actor="a")
    assert not AuditRecord.objects.exists()


def leaked(directory, *texts) -> list:
    """Every form of any key in ``directory``, and its file text, found in
    ``texts``."""
    found = []
    for path in directory.iterdir():
        stored = path.read_bytes().strip()
        key = base64.b64decode(stored)
        blobs = [t.encode() if isinstance(t, str) else t for t in texts]
        found += [
            form
            for form in [*encodings(key), stored]
            if any(form in blob for blob in blobs)
        ]
    return found


# --- the notice on every signed-in page ---------------------------------------


@pytest.mark.parametrize("url", ["/", "/settings/logs/", "/credentials/", "/no-such/"])
def test_signed_in_pages_show_the_notice_with_the_facts(signed_in, url):
    """UI-R-022: a warning notice (icon, title, words) above the content of
    every signed-in page, a not-found page included, with the key's file,
    ID, fingerprint and the command that prints it; it has no dismiss
    control, only the confirmation form."""
    (key,) = secrets.escrow_keys()
    page = text(signed_in.get(url))
    region = notice(page)
    assert 'class="notice notice-warning escrow-notice"' in region
    assert "#i-warning" in region and TITLE in region
    assert f"<code>{key.path}</code>" in region
    assert f"<code>{key.key_id}</code>" in region
    assert f"<code>{key.fingerprint}</code>" in region
    assert f"<code>{key.command}</code>" in region
    assert 'action="/escrow/confirm/"' in region and "data-inplace" in region
    assert "I saved this key in our password manager" in region
    assert shown_keys(region) == [escrow.shown(key)]
    assert "Dismiss" not in region and "i-close" not in region
    # Inside the main content, above the page's own heading.
    assert page.index('id="main"') < page.index("escrow-region") < page.rindex("<h1")


def test_confirm_is_unavailable_until_the_box_is_ticked(signed_in):
    """UI-R-013: Confirm is rendered unavailable, with its reason as words,
    and the tickbox gates it (sync.js's data-gates)."""
    region = notice(text(signed_in.get("/")))
    button = region[region.index('id="escrow-confirm"') :].split(">", 1)[0]
    assert 'data-unavailable="prerequisite"' in button
    reason = "Tick “I saved this key in our password manager” to confirm."
    assert f'data-reason-prerequisite="{reason}"' in button
    assert 'data-gates="escrow-confirm"' in region
    # Never restored ticked by the browser on a reload or a history
    # navigation: a tick is given for the keys shown on this load only.
    box = region[region.index('id="escrow-saved"') :].split(">", 1)[0]
    assert 'autocomplete="off"' in box and "checked" not in box


def test_several_keys_are_listed_and_named_in_the_plural(signed_in, sync_keyring):
    """Every unescrowed key is listed; the words follow the count."""
    keyring.create(sync_keyring, LATER)
    region = notice(text(signed_in.get("/")))
    assert len(shown_keys(region)) == 2
    assert "Save the master keys in the password manager" in region
    assert "I saved these keys in our password manager" in region
    assert "Confirm keys saved" in region


def test_signed_out_and_setup_pages_have_no_notice(signed_in):
    """Sign-in (no session) and the setup pages (no sidebar, their own
    escrow step) never show it; nor does a signed-in page once confirmed."""
    assert notice(text(Client().get("/sign-in/"))) == ""
    assert "escrow-region" not in text(Client().get("/no-such/"))
    assert "escrow-region" not in text(signed_in.get("/setup/"))
    secrets.confirm_escrow(secrets.escrow_keys(), actor="a")
    assert "escrow-region" not in text(signed_in.get("/"))


def test_a_replaced_key_shows_the_notice_again(signed_in, monkeypatch):
    """A confirmed key whose fingerprint changed (the file replaced under the
    same ID) is asked about again."""
    (key,) = secrets.escrow_keys()
    secrets.confirm_escrow([key], actor="a")
    assert "escrow-region" not in text(signed_in.get("/"))
    replaced = secrets.EscrowKey(key.key_id, key.path, "0000 0000 0000 0000")
    monkeypatch.setattr(secrets, "escrow_keys", lambda: [replaced])
    assert "0000 0000 0000 0000" in notice(text(signed_in.get("/")))


def test_a_rotated_key_is_not_asked_about(signed_in, sync_keyring, monkeypatch):
    """``rotate-key``'s typed ID is the escrow confirmation: once the first key
    is confirmed and a new one rotated in, no page shows the notice."""
    secrets.confirm_escrow(secrets.escrow_keys(), actor="a")
    new_id = keyring.new_key_id(LATER)
    monkeypatch.setattr(keyring, "new_key_id", lambda now=None: new_id)
    call_command("rotate_key", stdin=StringIO(new_id + "\n"), stdout=StringIO())
    assert [key.key_id for key in secrets.escrow_keys()][-1] == new_id
    assert "escrow-region" not in text(signed_in.get("/"))


# --- confirming ---------------------------------------------------------------


def test_confirming_in_place_records_and_answers_with_the_region(signed_in):
    """UI-R-010: the helper's request gets the region's HTML (a success
    notice that takes focus, data-inplace-focus), with status words; escrow
    is recorded as the signed-in administrator; later pages are clear."""
    page = signed_in.get("/")
    response = confirm(signed_in, page)
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == escrow.REGION
    assert unquote(response["X-ParishKit-Status"]) == "Confirmed."
    body = text(response)
    assert "<html" not in body
    assert 'class="notice notice-success escrow-done"' in body
    assert "data-inplace-focus" in body and 'tabindex="-1"' in body
    assert "the master key is saved in the password manager" in body
    assert secrets.unescrowed() == []
    (record,) = AuditRecord.objects.filter(action="keyring.escrow_confirmed")
    assert record.actor == "admin@example.org"
    assert "escrow-region" not in text(signed_in.get("/"))


def test_confirming_without_the_helper_returns_to_the_page(signed_in):
    """A browser posting the form itself (UI-R-001 makes that a test) goes
    back to the page it came from once recorded."""
    response = confirm(signed_in, headers={"Referer": "http://testserver/settings/"})
    assert (response.status_code, response["Location"]) == (
        303,
        "http://testserver/settings/",
    )
    assert secrets.unescrowed() == []


def test_confirming_needs_the_tickbox(signed_in):
    """UI-R-015: without the tickbox nothing is recorded; the box is marked,
    its error line says why, and a summary at the top of the form links to
    it; Confirm stays unavailable with its reason."""
    response = confirm(signed_in, ticked=False)
    assert response.status_code == 400
    assert unquote(response["X-ParishKit-Status"]) == "Not confirmed."
    body = text(response)
    message = "Tick “I saved this key in our password manager” to confirm."
    assert 'class="notice notice-danger error-summary"' in body
    assert (
        f'<a href="#escrow-saved" data-error-for="escrow-saved">{message}</a>' in body
    )
    box = body[body.index('id="escrow-saved"') :].split(">", 1)[0]
    assert 'aria-invalid="true"' in box
    assert message in body.split('id="escrow-saved-error"')[1]
    assert secrets.unescrowed() == secrets.escrow_keys()
    assert not AuditRecord.objects.filter(action="keyring.escrow_confirmed").exists()
    # Without the helper: the whole page, with the refused notice in it.
    page = text(confirm(signed_in, ticked=False, headers={}))
    assert "<html" in page and 'aria-invalid="true"' in notice(page)


def test_a_key_added_since_the_page_loaded_is_out_of_date(signed_in, sync_keyring):
    """UI-R-004: the form carries the keys it showed; a key added since makes
    the confirmation out of date, nothing is recorded, and the region shows
    the keys as they are now (the new one too) with the box unticked."""
    page = signed_in.get("/")
    added = keyring.create(sync_keyring, LATER)
    response = confirm(signed_in, page)
    assert response.status_code == 409
    assert unquote(response["X-ParishKit-Status"]) == (
        "Not confirmed: this page is out of date."
    )
    body = text(response)
    assert "This page is out of date" in body and "Nothing was recorded" in body
    assert f"<code>{added.id}</code>" in body and len(shown_keys(body)) == 2
    assert "checked" not in body[body.index('id="escrow-saved"') :].split(">", 1)[0]
    assert len(secrets.unescrowed()) == 2
    assert not AuditRecord.objects.filter(action="keyring.escrow_confirmed").exists()


def test_keys_confirmed_in_another_tab_leave_nothing_to_confirm(signed_in):
    """Out of date because someone confirmed meanwhile: nothing is recorded
    again, and the region says nothing needs confirming (and takes focus)."""
    page = signed_in.get("/")
    secrets.confirm_escrow(secrets.escrow_keys(), actor="someone@example.org")
    response = confirm(signed_in, page)
    assert response.status_code == 409
    body = text(response)
    assert "Nothing to confirm" in body and "data-inplace-focus" in body
    assert "escrow-confirm" not in body
    assert AuditRecord.objects.filter(action="keyring.escrow_confirmed").count() == 1


def test_a_post_without_keys_is_out_of_date(signed_in):
    """A form that names no key confirms nothing."""
    assert confirm(signed_in, keys=[]).status_code == 409
    assert secrets.unescrowed() == secrets.escrow_keys()


def test_confirming_needs_a_session_and_a_csrf_token(signed_in):
    """Sign-in is required (the helper gets 401 signed_out, a browser goes
    to sign-in) and so is the CSRF token."""
    keys = shown_keys(text(signed_in.get("/")))
    anonymous = Client()
    refused = confirm(anonymous, keys=keys)
    assert refused.status_code == 401 and refused.json()["error"] == "signed_out"
    assert confirm(anonymous, keys=keys, headers={}).status_code == 302
    checked = Client(enforce_csrf_checks=True)
    checked.cookies = signed_in.cookies
    assert confirm(checked, keys=keys).status_code == 403
    assert secrets.unescrowed() == secrets.escrow_keys()


def test_a_get_of_the_address_goes_to_the_dashboard(signed_in):
    """Sign-in can return here after a session ended mid-confirm: a GET
    changes nothing and shows the Dashboard, which asks again."""
    response = signed_in.get("/escrow/confirm/")
    assert (response.status_code, response["Location"]) == (303, "/")
    assert secrets.unescrowed() == secrets.escrow_keys()


def test_the_barrier_refuses_a_confirmation(signed_in, settings, tmp_path):
    """Only signing in and out and the appearance choice are exempt from the
    maintenance barrier (core spec); a confirmation waits for the update,
    and the notice stays, its Confirm locked by sync.js meanwhile."""
    keys = shown_keys(text(signed_in.get("/")))
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    response = confirm(signed_in, keys=keys)
    assert response.status_code == 503 and response.json()["error"] == "maintenance"
    assert secrets.unescrowed() == secrets.escrow_keys()
    page = text(signed_in.get("/"))
    assert "Sync is being updated or repaired" in page and TITLE in notice(page)


# --- the key never reaches a page ---------------------------------------------


def test_the_notice_never_renders_the_key(signed_in, sync_keyring):
    """UI-S-004: no page showing the notice, nor any answer of the confirm
    endpoint, nor the audit trail, holds a key in raw, base64, base64url or
    hex form, or the key file's text (real keys from the test keyring)."""
    keyring.create(sync_keyring, LATER)
    page = signed_in.get("/")
    answers = [
        page,
        signed_in.get("/settings/administrators/"),
        confirm(signed_in, page, ticked=False),
        confirm(signed_in, page, ticked=False, headers={}),
        confirm(signed_in, keys=["stale/key"]),
    ]
    assert all(notice(text(r)) or "escrow" in text(r) for r in answers)
    answers.append(confirm(signed_in, page))
    audit = repr(list(AuditRecord.objects.values()))
    assert leaked(sync_keyring, *(r.content for r in answers), audit) == []
