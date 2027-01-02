"""The Credentials page (#2213 slice 5a): slots, stored credentials, keys.

Sync UI spec "Credentials"; credential-store spec. Rules cited: UI-R-002
(navigation), UI-R-004 (out of date), UI-R-010 (in place), UI-R-017 (no
secret ever rendered), UI-R-018 (browser-local times), UI-R-022 (status
words) and UI-R-031 (empty tables).
"""

import importlib
import json
import re
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from unittest import mock
from urllib.parse import unquote

import pytest
from django.db import connection
from django.template import Context, Template
from django.utils import timezone

from parishkit.sync import audit
from parishkit.sync import secrets as store
from parishkit.sync.accounts.models import IdentityProvider
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core import credentials_page
from parishkit.sync.secrets import credentials, keyring, kinds, reencrypt, slots
from parishkit.sync.secrets.models import Credential

from .fake_module.slots import PATHS
from .leaks import leaked

pytestmark = pytest.mark.django_db

ME = "admin@example.org"
INPLACE = {"X-ParishKit-Inplace": "1"}
SLOTS = {**INPLACE, "X-ParishKit-Region": "slots-region"}


def flip_last_byte(ciphertext) -> bytes:
    """``ciphertext`` with its last byte changed, so it no longer decrypts.

    Flipping a bit always changes the byte; overwriting it with a fixed
    value would leave it unchanged whenever it already had that value.
    """
    data = bytes(ciphertext)
    return data[:-1] + bytes([data[-1] ^ 1])


# Shaped like real secrets, but random: never real ones.
API_KEY = "ps-api-key-5f1d9c0b7a3e4d21"
SLACK = "xoxb-1234-5678-AbCdEfGhIjKlMnOp"
# The private key's body: a newline-free part of it a page could hold alone.
KEY_BODY = "MIIEvQIBADANnotArealKeyJustTheShape0123=="
PRIVATE_KEY = f"-----BEGIN PRIVATE KEY-----\n{KEY_BODY}\n-----END PRIVATE KEY-----\n"
SERVICE_ACCOUNT = {
    "type": "service_account",
    "client_email": "sync@parish-project.iam.gserviceaccount.com",
    "private_key": PRIVATE_KEY,
    "private_key_id": "abc123def456",
}
CLIENT_SECRET = "oauth-client-secret-9a8b7c6d5e"
IDP_SECRET = "idp-client-secret-0f1e2d3c4b5a"
# A key ID later than the fixture key's, so it sorts newest.
LATER = datetime(2099, 1, 1, tzinfo=UTC)
LATER_ID = "sync-20990101T000000Z"


@pytest.fixture
def page(signed_in, settings):
    """A signed-in administrator with the made-up slot modules installed."""
    settings.SYNC_MODULES = PATHS
    return signed_in


@pytest.fixture(autouse=True)
def no_checks(monkeypatch):
    """No provider checks: every credential reads "Not checked"."""
    monkeypatch.setattr(kinds, "CHECKS", {})


def save(kind, fields, label):
    """Store a credential of ``kind`` as the page will, and return its name."""
    name, errors = credentials.save(kind, fields, label=label, actor=ME)
    assert errors == {}
    return name


def api_key(label="ParishSoft key", key=API_KEY):
    """An API key credential's name."""
    return save("api_key", {"key": key}, label)


def service_account(label="Workspace account"):
    """A Google service account credential's name."""
    fields = {"key_json": json.dumps(SERVICE_ACCOUNT), "subject": "admin@parish.org"}
    return save("google_service_account", fields, label)


def oauth(label="Constant Contact"):
    """An OAuth client credential's name, authorized (it has tokens)."""
    name = save(
        "oauth", {"client_id": "cc-client", "client_secret": CLIENT_SECRET}, label
    )
    value = kinds.with_tokens(
        store.get(name),
        access="access-token-abcdef",
        refresh="refresh-token-abcdef",
        expires=timezone.now() + timedelta(hours=1),
    )
    store.put(name, value, kind="oauth", label=label)
    return name


def text(response) -> str:
    """The response body."""
    return response.content.decode()


def row(body: str, slot: str) -> str:
    """The Slots table row of ``slot``."""
    match = re.search(
        rf'<tr[^>]*>\s*<th scope="row"><code class="cred-slot">{re.escape(slot)}</code>'
        r".*?</tr>",
        body,
        re.S,
    )
    assert match, slot
    return match.group(0)


def stored_row(body: str, label: str) -> str:
    """The Stored credentials row whose name starts with ``label``."""
    table = body.split('id="stored-table"')[1]
    match = re.search(
        rf'<th scope="row" class="cred-name">(?:<a [^>]*>)?{re.escape(label)}.*?</tr>',
        table,
        re.S,
    )
    assert match, label
    return match.group(0)


def bind(client, owner, slot, credential, *, version=None, headers=SLOTS):
    """Post the binding dialog's form as the page would."""
    data = {
        "version": credentials_page.bindings_version() if version is None else version,
        "owner": owner,
        "slot": slot,
        "credential": credential,
    }
    return client.post("/credentials/bind/", data, headers=headers)


def status_words(response) -> str:
    """The words the helper puts on the control's status line."""
    return unquote(response["X-ParishKit-Status"])


# ---- The page ----------------------------------------------------------------


def test_credentials_is_current_in_the_administration_group(page):
    """UI-R-002: under Administration, marked current; the heading matches;
    the header line is the prototype's, with Add credential beside it."""
    body = text(page.get("/credentials/"))
    group = body.split('<h2 class="nav-heading">Administration</h2>')[1].split("</ul>")[
        0
    ]
    assert 'href="/credentials/" aria-current="page"' in group
    assert "<h1>Credentials</h1>" in body
    assert "They are stored encrypted, and this page never shows them." in body
    assert re.search(
        r'<a class="btn btn-primary" href="/credentials/add/">.*?Add credential</a>',
        body,
    )
    assert "/static/sync/components/credentials.css" in body


def test_the_page_needs_sign_in(client):
    """Signed out: the page sends the browser to sign in, the helper gets 401."""
    assert client.get("/credentials/")["Location"].startswith("/sign-in/")
    response = client.post("/credentials/bind/", {}, headers=SLOTS)
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"
    assert client.post("/credentials/bind/", {})["Location"].startswith("/sign-in/")


def test_slots_list_the_core_first_then_each_module(page):
    """The core's slots first ("Sync itself", always on), then
    each module's slots by module name, with On or Off."""
    body = text(page.get("/credentials/"))
    order = re.findall(r'<code class="cred-slot">([^<]+)</code>', body)
    assert order == [
        "mail",
        "parishsoft",
        "constant_contact",
        "google.directory",
        "slack",
    ]
    core = row(body, "parishsoft")
    assert "ParishSoft connection" in core
    assert 'Sync itself<span class="cell-sub">On</span>' in core
    assert 'Constant Contact<span class="cell-sub">Off</span>' in row(
        body, "constant_contact"
    )


def test_with_no_modules_the_core_slots_still_show(signed_in, settings):
    """An empty module list renders: the core's slots are always there."""
    settings.SYNC_MODULES = []
    body = text(signed_in.get("/credentials/"))
    assert re.findall(r'<code class="cred-slot">([^<]+)</code>', body) == [
        "mail",
        "parishsoft",
    ]


def test_unset_slots_say_what_they_need(page):
    """UI-R-022: Not set with its icon; a required slot of a module that is
    off is needed before it is turned on; an optional one says so."""
    body = text(page.get("/credentials/"))
    directory = row(body, "google.directory")
    assert "#i-unset" in directory and "Not set" in directory
    assert "Needed before the module is turned on" in directory
    assert '<span class="subtle">None</span>' in directory
    assert "Choose a credential for google.directory" in directory
    assert "Optional" in row(body, "slack")
    assert "Needed: what uses it fails until it is set" in row(body, "parishsoft")


@pytest.mark.parametrize(
    ("setup", "badge", "word", "note"),
    [
        ("valid", "badge-success", "Valid", "Not checked"),
        ("expiring", "badge-warning", "Expires in 3 days", "Not checked"),
        ("refresh_failed", "badge-danger", "Refresh failed", "Not checked"),
        ("unreadable", "badge-danger", "Unreadable", "Its master key is missing"),
        ("not_authorized", "badge-warning", "Not authorized", "Not checked"),
    ],
)
def test_each_status_is_a_word_an_icon_and_a_colour(page, setup, badge, word, note):
    """UI-R-022: every state the slot API reports, on its row."""
    name = oauth()
    value = store.get(name)
    if setup == "expiring":
        store.put(
            name,
            value,
            kind="oauth",
            expires_at=timezone.now() + timedelta(days=2, hours=12),
        )
    elif setup == "refresh_failed":
        store.put(name, value, kind="oauth", refresh_failed_at=timezone.now())
    elif setup == "not_authorized":
        store.put(
            name, json.dumps({"client_id": "c", "client_secret": "s"}), kind="oauth"
        )
    slots.bind("contact", "constant_contact", name, actor=ME)
    if setup == "unreadable":
        row_ = Credential.objects.get(name=name)
        row_.ciphertext = flip_last_byte(row_.ciphertext)
        row_.save()
    body = row(text(page.get("/credentials/")), "constant_contact")
    assert f'<span class="badge {badge}">' in body and word in body
    assert note in body
    assert "Constant Contact" in body.split('class="cred-name">')[1]
    assert "Change credential for constant_contact" in body


def test_a_stale_binding_says_why(page, settings, monkeypatch):
    """Task 5.0: bound to a kind the slot no longer accepts reads Not set,
    with the reason and no credential named."""
    name = service_account()
    slots.bind("groups", "google.directory", name, actor=ME)
    from .fake_module import slots as fake

    monkeypatch.setitem(
        fake.GROUPS.credentials, "google.directory", slots.Slot(("oauth",), "Now OAuth")
    )
    assert (
        slots.status("groups", "google.directory").stale_kind
        == "google_service_account"
    )
    body = row(text(page.get("/credentials/")), "google.directory")
    assert "Not set" in body
    assert (
        "Bound to a Google service account, which this slot no longer accepts. "
        "Choose another credential." in body
    )
    assert '<span class="subtle">None</span>' in body
    assert "Change credential for google.directory" in body


def test_last_used_shows_in_the_browsers_time(page):
    """UI-R-018: a <time> in UTC that sync.js shows in the browser's zone,
    with a fallback of the same shape, never labelled UTC."""
    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ME)
    when = datetime(2026, 11, 29, 17, 30, tzinfo=UTC)
    Credential.objects.filter(name=name).update(last_used_at=when)
    body = text(page.get("/credentials/"))
    expected = '<time datetime="2026-11-29T17:30:00Z" data-local-time="compact">'
    assert expected in row(body, "parishsoft")
    assert expected in stored_row(body, "ParishSoft key")
    assert "UTC" not in body.split("<main")[1]
    assert '<td class="subtle">Never</td>' in row(body, "slack")


def test_the_local_time_tag():
    """Compact adds the year only for another year; full always has it."""
    template = Template(
        "{% load sync_time %}{% local_time at %}|"
        '{% local_time at "full" %}|{% local_time none %}'
    )
    at = timezone.now().replace(hour=9, minute=5, second=0, microsecond=0, tzinfo=UTC)
    compact, full, empty = template.render(Context({"at": at, "none": None})).split("|")
    assert f">{at:%b} {at.day}, 9:05 AM</time>" in compact
    assert f">{at:%b} {at.day}, {at.year}, 9:05 AM</time>" in full
    assert empty == ""
    old = datetime(2020, 1, 2, 23, 0, tzinfo=UTC)
    assert ">Jan 2, 2020, 11:00 PM<" in template.render(Context({"at": old}))


def test_a_linked_slot_is_marked_and_focused(page):
    """?module=…&slot=… (slots.binding_url) marks that row and asks sync.js
    to focus its button; an unknown pair marks nothing."""
    body = text(page.get(slots.binding_url("groups", "google.directory")))
    marked = row(body, "google.directory")
    assert '<tr class="cred-row-current" aria-current="true">' in marked
    assert "data-initial-focus" in marked
    assert body.count("data-initial-focus") == 1
    body = text(page.get("/credentials/?module=nope&slot=google.directory"))
    assert "data-initial-focus" not in body and "cred-row-current" not in body


def test_the_binding_dialog_lists_the_choices_that_fit(page):
    """Each row's dialog offers the stored credentials of the slot's kinds,
    the bound one checked, plus "No credential"; it posts in place with
    the version of every binding (UI-R-004, UI-R-010)."""
    first, second = api_key("Key one"), api_key("Key two", "ps-other-key-77")
    service_account()
    slots.bind("core", "parishsoft", second, actor=ME)
    body = text(page.get("/credentials/"))
    dialog = body.split('id="bind-dialog-core--parishsoft"')[1].split("</dialog>")[0]
    assert 'data-inplace data-inplace-region="slots-region"' in dialog
    assert f'name="version" value="{credentials_page.bindings_version()}"' in dialog
    assert f'value="{first}"' in dialog and "Workspace account" not in dialog
    assert re.search(rf'value="{second}"[^>]*checked', dialog)
    assert re.search(r'value=""(?! checked)>', dialog)
    assert "It takes an API key." in dialog
    assert 'data-dialog-open="bind-dialog-core--parishsoft"' in body
    empty = body.split('id="bind-dialog-contact--constant_5fcontact"')[1].split(
        "</dialog>"
    )[0]
    assert "No stored credential can fill it yet." in empty
    assert re.search(r'value="" checked>', empty)


def test_slots_differing_only_in_punctuation_get_their_own_ids(page):
    """Slot names that differ only in ".", "-" or "_" never share an id, so
    each button opens its own slot's dialog. (A manifest's slot names are
    lowercase; ids tell case apart all the same.)"""
    from .fake_module import slots as fake

    names = ["a.b", "a-b", "a_b", "a--b"]
    assert credentials_page.element_id("contact", "A.b") not in {
        credentials_page.element_id("contact", name) for name in names
    }
    for name in names:
        fake.CONTACT.credentials[name] = slots.Slot(("api_key",), "Punctuation")
    try:
        body = text(page.get("/credentials/"))
    finally:
        for name in names:
            del fake.CONTACT.credentials[name]
    ids = re.findall(r' id="([^"]+)"', body)
    assert len(ids) == len(set(ids))
    for name in names:
        element = credentials_page.element_id("contact", name)
        assert re.fullmatch(r"[A-Za-z0-9_-]+", element)
        dialog = dialog_of(body, element)
        assert f'name="slot" value="{name}"' in dialog
        assert f'data-dialog-open="bind-dialog-{element}"' in row(body, name)
    assert credentials_page.element_id("a--b", "c") != credentials_page.element_id(
        "a", "b--c"
    )
    assert credentials_page.element_id("groups", "google.directory") == (
        "groups--google_2edirectory"
    )


# ---- Stored credentials --------------------------------------------------------


def test_stored_credentials_show_facts_never_values(page):
    """Name with its slots, kind with its facts, who set it and when,
    fingerprint and key ID (UI-R-017)."""
    account = service_account()
    slots.bind("groups", "google.directory", account, actor=ME)
    api_key()
    body = text(page.get("/credentials/"))
    sa = stored_row(body, "Workspace account")
    assert '<span class="cell-sub">Slot google.directory</span>' in sa
    assert "Google service account" in sa and "Acts as: admin@parish.org" in sa
    assert f"Service account: {SERVICE_ACCOUNT['client_email']}" in sa
    assert ME in sa and 'data-local-time="compact"' in sa
    value = store.get(account)
    assert f'<code class="cred-fp">{credentials.fingerprint(value)}</code>' in sa
    assert re.search(r"SHA256:[0-9a-f]{4}…[0-9a-f]{4}", sa)
    key_id = store.current_keyring().newest.id
    assert f'<code class="cred-key">{key_id}</code>' in sa
    assert '<span class="cell-sub">Not used</span>' in stored_row(
        body, "ParishSoft key"
    )


def test_one_credential_in_several_slots_names_them_all(page):
    """ "Slots a, b" when one credential fills several."""
    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ME)
    from .fake_module import slots as fake

    # A second API-key slot, as a later module could declare.
    fake.CONTACT.credentials["api"] = slots.Slot(("api_key",), "Contact API")
    try:
        slots.bind("contact", "api", name, actor=ME)
        body = text(page.get("/credentials/"))
    finally:
        del fake.CONTACT.credentials["api"]
    assert "Slots api, parishsoft" in stored_row(body, "ParishSoft key")


def test_an_oauth_fingerprint_ignores_its_tokens():
    """Kind.identity: an OAuth client is fingerprinted by its client ID and
    secret, so a token refresh does not change it; other kinds by value."""
    name = oauth()
    before = next(item for item in credentials.listing() if item.name == name)
    value = kinds.with_tokens(
        store.get(name), access="new", refresh="new-refresh", expires=timezone.now()
    )
    store.put(name, value, kind="oauth", label="Constant Contact")
    after = next(item for item in credentials.listing() if item.name == name)
    assert before.fingerprint == after.fingerprint
    expected = json.dumps(
        {"client_id": "cc-client", "client_secret": CLIENT_SECRET}, sort_keys=True
    )
    assert after.fingerprint == credentials.fingerprint(expected)
    name = api_key()
    key = next(item for item in credentials.listing() if item.name == name)
    assert key.fingerprint == credentials.fingerprint(API_KEY)


def test_an_unreadable_credential_has_no_fingerprint(page):
    """Its key is gone: "Unreadable" in place of the fingerprint."""
    name = api_key()
    row_ = Credential.objects.get(name=name)
    row_.ciphertext = flip_last_byte(row_.ciphertext)
    row_.save()
    body = stored_row(text(page.get("/credentials/")), "ParishSoft key")
    assert "cred-fp" not in body and "Unreadable" in body


def test_secrets_with_no_module_kind_are_listed_read_only(page):
    """Q3: the sign-in client secret points to Settings; any other secret
    is Sync's own. Neither is offered to a slot, and neither has an action."""
    store.put(IdentityProvider.CLIENT_SECRET, IDP_SECRET, actor=ME)
    store.put("sync.internal", "internal-secret-value-123")
    body = text(page.get("/credentials/"))
    idp = stored_row(body, "Sign-in client secret")
    link = '<a href="/settings/sign-in/">Settings</a>'
    assert f"Used for sign-in; change it in {link}" in idp
    assert "<td>Secret</td>" in idp and "Not tracked" in idp
    assert credentials.fingerprint(IDP_SECRET) in idp
    other = stored_row(body, "sync.internal")
    assert "Used by Sync itself" in other
    for item in (idp, other):
        assert "<button" not in item and "<form" not in item
    dialogs = [part.split("</dialog>")[0] for part in body.split("<dialog")[1:]]
    assert all(
        IdentityProvider.CLIENT_SECRET not in d and "sync.internal" not in d
        for d in dialogs
    )


def test_with_nothing_stored_the_table_says_so(page):
    """UI-R-031: the headings stay, one row says why."""
    body = text(page.get("/credentials/"))
    table = body.split('id="stored-table"')[1]
    assert '<th scope="col">Fingerprint</th>' in table
    assert "No credentials stored yet." in table


# ---- Binding in place ----------------------------------------------------------


def test_binding_saves_in_place_and_is_audited_without_values(page):
    """UI-R-010: the Slots region comes back (with the Stored credentials
    table for sync.js to swap beside it), the status line says what changed,
    and the audit names the slot and credential only."""
    name = api_key()
    response = bind(page, "core", "parishsoft", name)
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "slots-region"
    assert (
        status_words(response)
        == "Saved. The slot parishsoft uses “ParishSoft key” now."
    )
    body = text(response)
    assert "<h1>" not in body and 'class="table cred-slots"' in body
    assert '<template data-inplace-also="stored-region">' in body
    assert "Slot parishsoft" in body.split("data-inplace-also")[1]
    assert slots.bindings() == {("core", "parishsoft"): name}
    record = AuditRecord.objects.get(action="credential.bound")
    assert (record.actor, record.target, record.module) == (
        ME,
        "core.parishsoft",
        "core",
    )
    assert leaked(API_KEY.encode(), json.dumps(record.details)) == []

    response = bind(page, "core", "parishsoft", name)
    assert (
        status_words(response)
        == "Nothing changed: the slot parishsoft already uses that."
    )
    assert AuditRecord.objects.filter(action="credential.bound").count() == 1

    response = bind(page, "core", "parishsoft", "")
    assert status_words(response) == "Saved. The slot parishsoft has no credential now."
    assert slots.bindings() == {}
    unbound = AuditRecord.objects.get(action="credential.unbound")
    assert (unbound.actor, unbound.module) == (ME, "core")
    assert store.get(name) == API_KEY  # the credential stays stored


def test_binding_without_the_helper_returns_to_the_page(page):
    """A browser posting the form itself is sent back to the page."""
    response = bind(page, "core", "parishsoft", api_key(), headers={})
    assert (response.status_code, response["Location"]) == (303, "/credentials/")
    assert page.get("/credentials/bind/")["Location"] == "/credentials/"


def dialog_of(body: str, element: str) -> str:
    """The binding dialog whose id fragment is ``element``, opening tag on."""
    start = body.index(f'<dialog class="dialog cred-dialog" id="bind-dialog-{element}"')
    return body[start : body.index("</dialog>", start)]


def radios(dialog: str, mark: str) -> list[str]:
    """The values of a dialog's radios carrying ``mark`` as an attribute
    (``checked``: the markup default; ``data-dialog-checked``: the kept
    choice sync.js checks on showing the dialog)."""
    return [
        value
        for value, attrs in re.findall(
            r'<input type="radio"[^>]*value="([^"]*)"([^>]*)>', dialog
        )
        if mark in attrs.split()
    ]


def test_a_stale_binding_save_is_refused_out_of_date(page):
    """UI-R-004: any binding changed since the page loaded refuses the save
    (409). The region shows the bindings as they are now, under the current
    version, with the slot's dialog back open (data-dialog-show, opened by
    its row's button), the person's choice still selected and a notice
    saying what the slot holds now; Save then applies the choice with no
    reload. The markup default is the current binding and the kept choice
    is ``data-dialog-checked``, so closing (form.reset) discards it; the
    notice is ``data-dialog-transient``, so closing removes it."""
    first, second = api_key("Key one"), api_key("Key two", "ps-other-key-77")
    version = credentials_page.bindings_version()
    slots.bind("core", "parishsoft", first, actor="other@example.org")
    response = bind(page, "core", "parishsoft", second, version=version)
    assert response.status_code == 409
    assert status_words(response) == "Not saved: this page is out of date."
    body = text(response)
    assert slots.bindings() == {("core", "parishsoft"): first}
    assert "Key one" in row(body, "parishsoft")  # the current binding
    dialog = dialog_of(body, "core--parishsoft")
    assert 'data-dialog-show data-opened-by="bind-core--parishsoft"' in dialog
    current = credentials_page.bindings_version()
    assert current != version
    assert f'name="version" value="{current}"' in dialog
    assert radios(dialog, "data-dialog-checked") == [second]
    assert radios(dialog, "checked") == [first]
    notice = dialog.split('class="notice notice-danger error-summary')[1]
    assert notice.split(">")[0].endswith("data-dialog-transient")
    assert "This page is out of date" in notice
    assert "The slot parishsoft uses “Key one” now." in notice
    assert "Your choice is still selected: Save applies it now." in notice
    # Only that dialog opens; the notice above the table stays for after it
    # closes, but the dialog's own summary is the one that takes focus.
    assert body.count("data-dialog-show") == 1
    assert body.count("error-summary") == 1
    assert "The slots below are current." in body.split("<table")[0]

    again = bind(page, "core", "parishsoft", second, version=current)
    assert again.status_code == 200
    assert slots.bindings() == {("core", "parishsoft"): second}
    assert "data-dialog-show" not in text(again)
    assert bind(page, "core", "parishsoft", second, version="").status_code == 409


def test_an_out_of_date_save_says_when_the_slot_was_emptied(page):
    """The dialog's notice says the slot is empty now; "No credential",
    the current state, is the markup default."""
    first, second = api_key("Key one"), api_key("Key two", "ps-other-key-77")
    slots.bind("core", "parishsoft", first, actor=ME)
    version = credentials_page.bindings_version()
    slots.unbind("core", "parishsoft", actor="other@example.org")
    response = bind(page, "core", "parishsoft", second, version=version)
    dialog = dialog_of(text(response), "core--parishsoft")
    assert "The slot parishsoft has no credential now." in dialog
    assert radios(dialog, "data-dialog-checked") == [second]
    assert radios(dialog, "checked") == [""]
    assert "Your choice is still selected: Save applies it now." in dialog


def test_an_out_of_date_save_of_a_choice_gone_says_to_choose_again(page):
    """The chosen credential was deleted meanwhile: it is not kept, and the
    notice does not claim it is still selected; it says the credential is
    no longer available and asks for another. The current binding is
    what the dialog shows."""
    first = api_key("Key one")
    version = credentials_page.bindings_version()
    slots.bind("core", "parishsoft", first, actor="other@example.org")
    response = bind(page, "core", "parishsoft", "api-key.deleted", version=version)
    assert response.status_code == 409
    dialog = dialog_of(text(response), "core--parishsoft")
    assert "data-dialog-show" in dialog
    assert radios(dialog, "checked") == [first]
    assert radios(dialog, "data-dialog-checked") == []
    assert "api-key.deleted" not in dialog
    assert "Your choice is still selected" not in dialog
    assert (
        "The slot parishsoft uses “Key one” now. The credential you chose is "
        "no longer available: choose again."
    ) in dialog


def test_an_out_of_date_save_for_a_slot_that_is_gone_heads_the_region(page):
    """No dialog to bring back (a module was removed): the region's own
    notice is the summary that takes focus."""
    version = credentials_page.bindings_version()
    slots.bind("core", "parishsoft", api_key(), actor="other@example.org")
    body = text(bind(page, "groups", "gone", "", version=version))
    assert "data-dialog-show" not in body
    notice = body.split("<table")[0]
    assert 'class="notice notice-danger error-summary" tabindex="-1"' in notice
    assert "This page is out of date" in notice


@pytest.mark.parametrize(
    ("owner", "slot", "credential", "words"),
    [
        (
            "core",
            "parishsoft",
            "slack-token.nope",
            "it was deleted or is of another kind",
        ),
        ("core", "parishsoft", "SLACK", "it was deleted or is of another kind"),
        ("groups", "gone", "", "That slot no longer exists"),
        ("nope", "parishsoft", "", "That slot no longer exists"),
    ],
)
def test_a_binding_that_cannot_be_made_is_refused(page, owner, slot, credential, words):
    """400: an unknown credential, one of another kind, or a slot that is
    gone; nothing changes or is audited."""
    if credential == "SLACK":
        credential = save("slack_token", {"token": SLACK}, "Slack")
    response = bind(page, owner, slot, credential)
    assert response.status_code == 400
    assert status_words(response) == "Not saved: nothing was changed."
    assert words in text(response) and "error-summary" in text(response)
    assert slots.bindings() == {}
    assert (
        not AuditRecord.objects.filter(action__startswith="credential.")
        .exclude(action="credential.created")
        .exists()
    )


def test_binding_is_refused_during_maintenance(page, maintenance_flag):
    """Binding is configuration: the barrier refuses it (503)."""
    name = api_key()
    maintenance_flag.write_text("Updating to 1.4.0\n")
    response = bind(page, "core", "parishsoft", name)
    assert response.status_code == 503 and response.json()["error"] == "maintenance"
    assert slots.bindings() == {}


# ---- Encryption keys -----------------------------------------------------------


def keys_region(client) -> str:
    """The Encryption keys region, as Refresh reads it."""
    response = client.get(
        "/credentials/", headers={**INPLACE, "X-ParishKit-Region": "keys-region"}
    )
    assert response["X-ParishKit-Region"] == "keys-region"
    assert status_words(response) == "Updated."
    return text(response)


def test_keys_show_the_newest_key_and_its_count(page, sync_keyring):
    """One key holding every record: no progress, nothing retired."""
    api_key()
    body = keys_region(page)
    key_id = store.current_keyring().newest.id
    assert f"<dt>Newest key</dt><dd><code>{key_id}</code>" in body
    assert "added on the host" in body and 'data-local-time="full"' in body
    assert f"<code>{key_id}</code> 1 credential<" in body
    assert "Re-encrypting" not in body and 'role="progressbar"' not in body
    assert "parishkit-sync rotate-key" in body


def test_progress_mid_rotation_comes_from_the_records(page, sync_keyring):
    """Two keys with records on both: the counts, then the progress bar
    once re-encryption has started (its audit record)."""
    old_id = store.current_keyring().newest.id
    api_key("Old one")
    api_key("Old two", "ps-other-key-77")
    keyring.create(sync_keyring, LATER)
    api_key("New one", "ps-third-key-88")
    body = keys_region(page)
    assert f"<code>{LATER_ID}</code> 1 credential<" in body
    assert f"<code>{old_id}</code> 2 credentials<" in body
    assert "Waiting for a restart" in body and "1 of 3 credentials" in body
    audit.record("keyring.reencryption_started", actor="re-encryption", target=LATER_ID)
    body = keys_region(page)
    assert "Re-encrypting" in body
    bar = re.search(r'<div class="progress" role="progressbar"[^>]*>', body).group(0)
    assert 'aria-valuemin="0" aria-valuemax="3" aria-valuenow="1"' in bar
    assert 'aria-valuetext="1 of 3 credentials"' in bar


def test_a_finished_rotation_lists_the_old_key_as_retired(page, sync_keyring):
    """Every record moved: the old key is kept to read older backups."""
    old_id = store.current_keyring().newest.id
    api_key()
    keyring.create(sync_keyring, LATER)
    reencrypt.run()
    body = keys_region(page)
    assert "Re-encrypting" not in body
    assert f"<dt>Retired keys</dt><dd><code>{old_id}</code>" in body
    assert "kept to read older backups" in body


def rotated_with_two_old_records(sync_keyring) -> str:
    """Two records on the fixture key, then a newer key; the old key's ID."""
    old_id = store.current_keyring().newest.id
    api_key("Old one")
    api_key("Old two", "ps-other-key-77")
    keyring.create(sync_keyring, LATER)
    return old_id


def tamper(label: str) -> None:
    """Alter a record's ciphertext so that its own key no longer opens it."""
    row_ = Credential.objects.get(label=label)
    row_.ciphertext = flip_last_byte(row_.ciphertext)
    row_.save()


def audited(action: str, minutes_ago: int) -> None:
    """A re-encryption audit record for the newest key, ``minutes_ago``
    (explicit times, so a start and a finish never tie).

    The record is written at that time, never moved afterwards: the audit
    table refuses updates (its append-only triggers).
    """
    when = timezone.now() - timedelta(minutes=minutes_ago)
    with mock.patch("django.utils.timezone.now", return_value=when):
        audit.record(action, actor="re-encryption", target=LATER_ID)


def test_a_run_going_on_reads_re_encrypting(page, sync_keyring):
    """Started and not finished, with records that can move: running."""
    rotated_with_two_old_records(sync_keyring)
    audited("keyring.reencryption_started", 5)
    body = keys_region(page)
    assert "Re-encrypting" in body and "in the background" in body
    assert "Waiting for a restart" not in body
    # A new start after an earlier run's finish is a run going on too.
    audited("keyring.reencryption_finished", 4)
    audited("keyring.reencryption_started", 3)
    assert "Re-encrypting" in keys_region(page)


def test_a_finished_run_leaving_only_damaged_records_is_not_running(page, sync_keyring):
    """A record on an older key the keyring still holds, but whose
    ciphertext was altered, can never move: after the run it is under
    "Can't be read", and nothing says re-encryption is going on."""
    old_id = rotated_with_two_old_records(sync_keyring)
    tamper("Old two")
    reencrypt.run()
    assert reencrypt.key_counts() == {old_id: 1, LATER_ID: 1}
    body = keys_region(page)
    assert "<dt>Can't be read</dt><dd>1 credential<" in body
    assert "They were altered or damaged: store them again" in body
    assert "Re-encrypting" not in body and "Waiting for a restart" not in body
    assert 'role="progressbar"' not in body
    progress = reencrypt.progress()
    assert (progress.pending, progress.cannot_read) == (0, 1)
    assert not progress.reencrypting and not progress.waiting


def test_a_damaged_record_on_the_newest_key_is_counted(page, sync_keyring):
    """A record the newest key holds but cannot open is under "Can't be
    read" too, as the Stored credentials table marks it Unreadable."""
    api_key()
    tamper("ParishSoft key")
    body = keys_region(page)
    assert "<dt>Can't be read</dt><dd>1 credential<" in body
    assert "Re-encrypting" not in body and "Waiting for a restart" not in body


def test_the_keys_region_decrypts_each_record_once(page, sync_keyring, monkeypatch):
    """The page's one decrypt pass (``credentials.listing``, for the
    fingerprints) also tells progress which records can't be read."""
    from parishkit.sync.secrets.crypto import Keyring

    rotated_with_two_old_records(sync_keyring)
    tamper("Old two")
    opened = []
    decrypt = Keyring.decrypt

    def counted(self, name, sealed):
        """Count each decryption."""
        opened.append(name)
        return decrypt(self, name, sealed)

    monkeypatch.setattr(Keyring, "decrypt", counted)
    assert "<dt>Can't be read</dt><dd>1 credential<" in keys_region(page)
    assert sorted(opened) == sorted(Credential.objects.values_list("name", flat=True))


@pytest.mark.parametrize("how", ["incomplete", "crashed"])
def test_records_left_after_a_run_wait_for_a_restart(
    page, sync_keyring, monkeypatch, how
):
    """A run that finished with records it could move still left (the
    keyring broke part-way), or that an error stopped, is not going on:
    those records wait for Sync's next start."""
    rotated_with_two_old_records(sync_keyring)
    error = store.KeyringError("gone") if how == "incomplete" else RuntimeError()

    def fails(pk):
        """Each record's move fails with ``error``."""
        raise error

    monkeypatch.setattr(reencrypt, "_reencrypt_one", fails)
    if how == "incomplete":
        assert reencrypt.run() == {"moved": 0, "unreadable": 2, "left": 2}
    else:
        with pytest.raises(RuntimeError):
            reencrypt.run()
    finished = AuditRecord.objects.get(action="keyring.reencryption_finished")
    assert finished.outcome == ("incomplete" if how == "incomplete" else "failed")
    body = keys_region(page)
    assert "Waiting for a restart" in body and "Restart Sync on the host" in body
    assert "Re-encrypting" not in body and "0 of 2 credentials" in body
    assert "Can't be read" not in body


def test_records_no_key_can_read_are_counted(page):
    """A malformed key ID (SQLite lets a record hold bytes) is counted under
    "Can't be read" and never shown as re-encrypting."""
    api_key()
    api_key("Other", "ps-other-key-77")
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE sync_secrets_credential SET key_id = X'00ff' WHERE label = 'Other'"
        )
    body = keys_region(page)
    assert "<dt>Can't be read</dt><dd>1 credential<" in body
    assert "Re-encrypting" not in body and "Waiting for a restart" not in body


def test_without_a_key_the_page_names_the_host_command(page, settings):
    """No keyring yet: the keys region says how to make the first key."""
    settings.SYNC_KEYRING_DIR = None
    assert "parishkit-sync create-key" in keys_region(page)


def test_an_unusable_keyring_is_explained(page, sync_keyring):
    """A keyring problem is a notice naming the file, never a server error."""
    sync_keyring.chmod(0o777)
    try:
        body = keys_region(page)
    finally:
        sync_keyring.chmod(0o700)
    assert "The keyring can't be read" in body and "mode 0700" in body


def test_progress_depends_only_on_the_database_and_keyring(sync_keyring):
    """Gunicorn's workers share no memory: the same answer after the module
    is loaded afresh, and nothing at module level holds progress."""
    api_key()
    keyring.create(sync_keyring, LATER)
    first = asdict(reencrypt.progress())
    fresh = importlib.reload(reencrypt)
    assert asdict(fresh.progress()) == first
    assert first["counts"] and first["newest"] == LATER_ID
    mutable = [
        name
        for name, value in vars(fresh).items()
        if not name.startswith("__") and isinstance(value, dict | list | set)
    ]
    assert mutable == []


# ---- Never a secret (UI-R-017) -------------------------------------------------


def test_the_leak_check_finds_escaped_values():
    """leaks.encodings covers what a template or JSON would write: a
    service account's value autoescaped into a page, or its key body in a
    JSON string, is found; the fingerprint is not one of its forms."""
    value = json.dumps(SERVICE_ACCOUNT)
    page_text = Template("<p>{{ value }}</p>").render(Context({"value": value}))
    assert "&quot;private_key&quot;" in page_text
    assert leaked(value.encode(), page_text) != []
    assert leaked(KEY_BODY.encode(), json.dumps({"k": KEY_BODY})) != []
    assert leaked(PRIVATE_KEY.encode(), json.dumps(PRIVATE_KEY)) != []
    assert leaked(value.encode(), credentials.fingerprint(value)) == []


def test_no_stored_value_reaches_the_page_in_any_encoding(page):
    """Several credentials of every kind and the sign-in secret: neither the
    whole page nor any region answer holds any value, in any encoding,
    escaped for HTML or JSON included."""
    names = [
        api_key(),
        save("slack_token", {"token": SLACK}, "Slack"),
        service_account(),
        oauth(),
        save(
            "oauth",
            {"client_id": "second", "client_secret": "second-secret-1234"},
            "Second",
        ),
    ]
    store.put(IdentityProvider.CLIENT_SECRET, IDP_SECRET)
    slots.bind("core", "parishsoft", names[0], actor=ME)
    slots.bind("groups", "google.directory", names[2], actor=ME)
    pages = [
        text(page.get("/credentials/")),
        text(page.get("/credentials/", headers=SLOTS)),
        keys_region(page),
        text(bind(page, "contact", "constant_contact", names[3])),
        text(bind(page, "groups", "slack", names[1], version="stale")),
    ]
    values = [store.get(name) for name in [*names, IdentityProvider.CLIENT_SECRET]]
    # Each secret part too, the newline-free key body among them; leaked()
    # also looks for every one HTML- and JSON-escaped, as a template or a
    # JSON answer would write it.
    parts = [
        API_KEY,
        SLACK,
        PRIVATE_KEY,
        KEY_BODY,
        CLIENT_SECRET,
        "second-secret-1234",
        "access-token-abcdef",
        "refresh-token-abcdef",
        IDP_SECRET,
    ]
    for secret in [*values, *parts]:
        assert leaked(secret.encode(), *pages) == [], secret[:8]
