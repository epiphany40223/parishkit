"""The Credentials page's actions (#2213 slice 5b): Add, Replace, Delete,
Reveal and Reconnect.

Sync UI spec "Credentials"; credential-store spec "Display and reveal".
Rules cited: UI-R-002 (navigation), UI-R-004 (out of date), UI-R-010 (in
place), UI-R-013 (unavailable with a reason), UI-R-015 (field errors),
UI-R-017 and UI-S-004 (secrets are never shown back, but for the audited
Reveal) and UI-R-032 (row actions and their dialogs).
"""

import html
import json
import logging
import re
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from parishkit.sync import secrets as store
from parishkit.sync.accounts import sessions
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core import credential_actions, credentials_page
from parishkit.sync.modules import storage
from parishkit.sync.secrets import credentials, kinds, slots
from parishkit.sync.secrets.models import Credential

from .fake_module.slots import PATHS
from .leaks import leaked
from .test_credentials_page import (
    API_KEY,
    CLIENT_SECRET,
    IDP_SECRET,
    INPLACE,
    KEY_BODY,
    ME,
    PRIVATE_KEY,
    SERVICE_ACCOUNT,
    SLACK,
    api_key,
    oauth,
    save,
    service_account,
    status_words,
    stored_row,
    text,
)

pytestmark = pytest.mark.django_db

FORM = {**INPLACE, "X-ParishKit-Region": "form-region"}
STORED = {**INPLACE, "X-ParishKit-Region": "stored-region"}
PAGE = {**INPLACE, "X-ParishKit-Region": "credential-region"}
NEW_KEY = "ps-api-key-new-9f8e7d6c5b4a"
ACCESS = "access-token-abcdef"
REFRESH = "refresh-token-abcdef"


@pytest.fixture
def page(signed_in, settings):
    """A signed-in administrator with the made-up slot modules installed,
    fresh from a step-up sign-in, so Reveal is open."""
    settings.SYNC_MODULES = PATHS
    reauth_age(signed_in, 0)
    return signed_in


@pytest.fixture(autouse=True)
def no_checks(monkeypatch):
    """No provider checks unless a test registers one."""
    monkeypatch.setattr(kinds, "CHECKS", {})


def url(name: str, action: str = "") -> str:
    """A credential's page, or one of its actions' addresses."""
    return f"/credentials/{name}/{action + '/' if action else ''}"


def version_of(name: str) -> str:
    """The Replace form's version of credential ``name``."""
    return credential_actions.form_version(credentials.stored(name))


def delete_version_of(name: str) -> str:
    """The Delete dialog's version of credential ``name``."""
    return credentials_page.delete_version(
        credentials.stored(name).set_at, slots.uses().get(name, [])
    )


def replace(client, name, data, *, version=None, headers=FORM):
    """Post the Replace form as the page would."""
    data = {"version": version_of(name) if version is None else version, **data}
    return client.post(url(name, "replace"), data, headers=headers)


def delete(client, name, *, version=None, headers=STORED):
    """Post a Delete dialog's form as the page would."""
    version = delete_version_of(name) if version is None else version
    return client.post(url(name, "delete"), {"version": version}, headers=headers)


def reveal(client, name, headers=INPLACE):
    """Post Reveal as the page's script does."""
    return client.post(url(name, "reveal"), headers=headers)


def reauth_age(client, seconds: float) -> None:
    """Make the session's step-up authentication ``seconds`` old, as a
    step-up sign-in records it (``sessions.step_up``)."""
    session = client.session
    session[sessions.REAUTH_AT] = time.time() - seconds
    session.save()


def audits(action: str) -> list[AuditRecord]:
    """Every audit record of ``action``, oldest first."""
    return list(AuditRecord.objects.filter(action=action).order_by("pk"))


def assert_no_value_audited(action: str, *values: str) -> None:
    """No audit record of ``action`` holds any of ``values``, in any encoding."""
    for record in audits(action):
        for value in values:
            found = leaked(value.encode(), record.target, json.dumps(record.details))
            assert found == [], record.pk


def turn_on(module: str) -> None:
    """Turn a made-up module on, as its page would."""
    storage.set_module_enabled(module, True, actor=ME)


def dialog(body: str, name: str) -> str:
    """The Delete dialog of credential ``name``."""
    element = credentials_page.escape_id(name)
    start = body.index(f'id="delete-dialog-{element}"')
    return body[start : body.index("</dialog>", start)]


# ---- Add -------------------------------------------------------------------------


def test_add_credential_starts_with_the_kind(page):
    """UI-R-002: Add credential opens a page under Credentials, with a way
    back, offering each kind's own form."""
    body = text(page.get("/credentials/add/"))
    assert "<h1>Add credential</h1>" in body
    assert 'href="/credentials/" aria-current="page"' in body
    assert '<li><a href="/credentials/">Credentials</a></li>' in body
    for kind in kinds.KINDS.values():
        assert f'href="/credentials/add/{kind.name}/"' in body
        assert kind.label in body
    assert page.get("/credentials/add/nope/").status_code == 404


def test_the_add_form_is_built_from_the_kinds_fields(page):
    """Each field of the kind; a secret is a masked field with Show that
    opts out of password managers (UI-R-017); the name's length is capped."""
    body = text(page.get("/credentials/add/google_service_account/"))
    assert "<h1>Add a Google service account</h1>" in body
    assert f'maxlength="{credentials.MAX_LABEL}"' in body
    secret = re.search(r'<input [^>]*name="key_json"[^>]*>', body).group(0)
    for attribute in (
        'type="password"',
        'autocomplete="off"',
        "data-1p-ignore",
        'data-lpignore="true"',
        "data-bwignore",
        'data-form-type="other"',
    ):
        assert attribute in secret
    assert "value=" not in secret
    assert 'data-secret-toggle="cf-key_json"' in body
    subject = re.search(r'<input [^>]*name="subject"[^>]*>', body).group(0)
    assert 'type="text"' in subject
    assert 'data-inplace data-inplace-region="form-region"' in body


def test_add_saves_in_place_and_is_audited_without_the_value(page):
    """UI-R-010: the form's region comes back as a notice that takes focus,
    the status line names it; the credential reads Not checked (no
    provider check yet), and the audit holds no value."""
    response = page.post(
        "/credentials/add/api_key/",
        {"label": "ParishSoft key", "key": API_KEY},
        headers=FORM,
    )
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "form-region"
    assert status_words(response) == "Added “ParishSoft key”."
    body = text(response)
    assert "data-inplace-focus" in body and "<h1>" not in body
    (item,) = credentials.listing()
    assert (item.label, item.kind, item.checked) == ("ParishSoft key", "api_key", False)
    assert f'href="{url(item.name)}"' in body
    assert store.get(item.name) == API_KEY
    (record,) = audits("credential.created")
    assert record.details == {
        "kind": "api_key",
        "label": "ParishSoft key",
        "checked": False,
    }
    assert leaked(API_KEY.encode(), body, json.dumps(record.details)) == []


def test_add_without_the_helper_goes_to_the_new_credential(page):
    """A browser posting the form itself lands on the new credential."""
    response = page.post(
        "/credentials/add/slack_token/", {"label": "Slack", "token": SLACK}
    )
    (item,) = credentials.listing()
    assert (response.status_code, response["Location"]) == (303, url(item.name))


def test_a_refused_add_marks_each_field_and_never_echoes_a_secret(page):
    """UI-R-015: 400, each field marked with its message and listed in a
    summary; the typed name comes back, the secret never does."""
    response = page.post(
        "/credentials/add/slack_token/",
        {"label": "", "token": "not a token"},
        headers=FORM,
    )
    assert response.status_code == 400
    assert status_words(response) == credential_actions.REFUSED
    body = text(response)
    assert 'class="notice notice-danger error-summary"' in body
    assert "Fix 2 problems to save" in body
    assert re.search(r'id="cf-label"[^>]*aria-invalid="true"', body)
    assert re.search(r'name="token"[^>]*aria-invalid="true"', body)
    assert 'href="#cf-token"' in body and 'href="#cf-label"' in body
    assert "not a token" not in body
    assert credentials.listing() == []
    body = text(
        page.post(
            "/credentials/add/oauth/",
            {"label": "Mine", "client_id": "", "client_secret": CLIENT_SECRET},
            headers=FORM,
        )
    )
    assert 'value="Mine"' in body
    assert leaked(CLIENT_SECRET.encode(), body) == []


def test_a_failed_provider_check_refuses_and_says_why(page, monkeypatch):
    """The kind's check refuses: nothing is stored and its words show; on
    Replace the old value stays."""

    def check(value):
        """The provider refuses every value."""
        raise kinds.CheckFailed("ParishSoft refused this key.")

    name = api_key()
    monkeypatch.setitem(kinds.CHECKS, "api_key", check)
    response = page.post(
        "/credentials/add/api_key/", {"label": "Two", "key": NEW_KEY}, headers=FORM
    )
    assert response.status_code == 400
    assert "ParishSoft refused this key." in text(response)
    assert "Nothing was saved" in text(response)
    assert [item.name for item in credentials.listing()] == [name]
    response = replace(page, name, {"label": "ParishSoft key", "key": NEW_KEY})
    assert response.status_code == 400
    assert "ParishSoft refused this key." in text(response)
    assert store.get(name) == API_KEY
    assert not audits("credential.replaced")


def test_a_passed_check_saves_checked(page, monkeypatch):
    """A kind whose check passes saves; the credential is no longer
    "Not checked"."""
    monkeypatch.setitem(kinds.CHECKS, "api_key", lambda value: None)
    page.post("/credentials/add/api_key/", {"label": "K", "key": API_KEY}, headers=FORM)
    (item,) = credentials.listing()
    assert item.checked


# ---- Replace -----------------------------------------------------------------


def test_replace_starts_from_the_saved_name_and_non_secret_fields(page):
    """The prototype's Replace page: the name and the non-secret fields as
    saved; the secret field empty, saying one is saved."""
    name = oauth()
    body = text(page.get(url(name, "replace")))
    assert "<h1>Replace Constant Contact</h1>" in body
    assert f'<a href="{url(name)}">Constant Contact</a>' in body
    assert 'value="Constant Contact"' in body
    assert re.search(r'name="client_id"[^>]*value="cc-client"', body)
    assert "One is saved; it is never shown here." in body
    assert f'name="version" value="{version_of(name)}"' in body
    account = service_account()
    body = text(page.get(url(account, "replace")))
    assert re.search(r'name="subject"[^>]*value="admin@parish.org"', body)
    for secret in (CLIENT_SECRET, ACCESS, REFRESH, PRIVATE_KEY, KEY_BODY):
        assert leaked(secret.encode(), body) == []


def test_replace_saves_in_place_with_the_new_fingerprint(page):
    """UI-R-010: the form comes back under the new version; the status line
    gives the new fingerprint; audited as replaced, without the value."""
    name = api_key()
    response = replace(page, name, {"label": "Renamed", "key": NEW_KEY})
    assert response.status_code == 200
    expected = credentials.fingerprint(NEW_KEY)
    assert status_words(response) == (
        f"Replaced. New fingerprint {expected}. The next run uses it."
    )
    assert store.get(name) == NEW_KEY
    assert credentials.stored(name).label == "Renamed"
    assert f'name="version" value="{version_of(name)}"' in text(response)
    (record,) = audits("credential.replaced")
    assert record.target == name and record.details["label"] == "Renamed"
    assert leaked(NEW_KEY.encode(), text(response), json.dumps(record.details)) == []
    response = replace(page, name, {"label": "Renamed", "key": API_KEY}, headers={})
    assert (response.status_code, response["Location"]) == (303, url(name))


def test_an_out_of_date_replace_keeps_what_was_typed_but_the_secret(page):
    """UI-R-004: replaced by someone else since the form loaded: 409,
    nothing saved, the typed non-secret fields kept, the secret not, under
    the current version, so a second save applies."""
    name = oauth()
    old = version_of(name)
    credentials.save(
        "oauth",
        {"client_id": "cc-client", "client_secret": "their-secret-123"},
        label="Constant Contact",
        actor="other@example.org",
        name=name,
    )
    data = {"label": "Mine", "client_id": "typed-id", "client_secret": CLIENT_SECRET}
    response = replace(page, name, data, version=old)
    assert response.status_code == 409
    assert status_words(response) == credential_actions.OUT_OF_DATE
    body = text(response)
    assert "This page is out of date" in body and "other@example.org" in body
    assert 'value="Mine"' in body and 'value="typed-id"' in body
    assert leaked(CLIENT_SECRET.encode(), body) == []
    assert json.loads(store.get(name))["client_secret"] == "their-secret-123"
    current = version_of(name)
    assert current != old and f'name="version" value="{current}"' in body
    assert replace(page, name, data, version=current).status_code == 200
    assert json.loads(store.get(name))["client_id"] == "typed-id"


def test_a_replace_saved_meanwhile_is_caught_under_the_lock(page, monkeypatch):
    """The version is checked again in save's write transaction, after the
    provider check: a replacement landing during the check is not
    overwritten."""
    name = api_key()

    def check(value):
        """Someone else replaces the key while the provider is asked."""
        Credential.objects.filter(name=name).update(
            set_at=datetime(2030, 1, 1, tzinfo=UTC)
        )

    monkeypatch.setitem(kinds.CHECKS, "api_key", check)
    response = replace(page, name, {"label": "ParishSoft key", "key": NEW_KEY})
    assert response.status_code == 409
    assert store.get(name) == API_KEY


def test_a_replace_of_a_deleted_credential_says_so(page):
    """Deleted meanwhile: 409, nothing recreated, a way back."""
    name = api_key()
    version = version_of(name)
    credentials.delete(name, actor="other@example.org")
    response = replace(page, name, {"label": "X", "key": NEW_KEY}, version=version)
    assert response.status_code == 409
    assert "This credential no longer exists" in text(response)
    assert credentials.listing() == []
    assert page.get(url(name, "replace")).status_code == 404


# ---- Secrets with no module kind --------------------------------------------------


def test_secrets_with_no_module_kind_have_no_page_and_no_action(page):
    """The sign-in client secret and put()-stored rows: no page, no Replace,
    no Delete, no Reveal, ever."""
    store.put(IdentityProvider.CLIENT_SECRET, IDP_SECRET, actor=ME)
    store.put("sync.internal", "internal-secret-value-123")
    body = text(page.get("/credentials/"))
    for name, label in (
        (IdentityProvider.CLIENT_SECRET, "Sign-in client secret"),
        ("sync.internal", "sync.internal"),
    ):
        row = stored_row(body, label)
        assert '<a href="/credentials/' not in row and "<button" not in row
        assert f'id="delete-dialog-{credentials_page.escape_id(name)}"' not in body
        assert page.get(url(name)).status_code == 404
        assert page.get(url(name, "replace")).status_code == 404
        assert delete(page, name, version="").status_code == 409
        assert store.get(name) is not None
        response = reveal(page, name)
        assert response.status_code == 400
        assert response.json()["error"] == "not_revealable"
    for name in (IdentityProvider.CLIENT_SECRET, "sync.internal"):
        with pytest.raises(LookupError):
            credentials.delete(name, actor=ME)
    refused = audits("credential.revealed")
    assert [r.outcome for r in refused] == ["refused", "refused"]
    # Every refused Delete is audited, with no label (not a module
    # credential) and nothing of either value.
    names = [IdentityProvider.CLIENT_SECRET, "sync.internal"] * 2
    assert [
        (r.outcome, r.actor, r.target, r.details) for r in audits("credential.deleted")
    ] == [("refused", ME, name, {"label": "", "reason": "gone"}) for name in names]
    assert_no_value_audited(
        "credential.deleted", IDP_SECRET, "internal-secret-value-123"
    )


# ---- Sign-in, maintenance --------------------------------------------------------


def test_every_action_needs_a_session(client, page):
    """Signed out, the helper's requests get 401 signed_out; a browser's
    own POST goes to sign in. A removed administrator's session too."""
    name = api_key()
    page.logout()
    calls = [
        lambda h: client.post("/credentials/add/api_key/", {"label": "x"}, headers=h),
        lambda h: client.post(url(name, "replace"), {}, headers=h),
        lambda h: client.post(url(name, "delete"), {}, headers=h),
        lambda h: client.post(url(name, "reveal"), headers=h),
    ]
    for call in calls:
        response = call(FORM)
        assert response.status_code == 401
        assert response.json()["error"] == "signed_out"
        assert call({})["Location"].startswith("/sign-in/")
    assert client.get(url(name))["Location"].startswith("/sign-in/")


def test_a_removed_administrator_is_refused(page):
    """The entry was removed meanwhile: 401, nothing done."""
    name = api_key()
    AllowlistEntry.objects.filter(address=ME).update(user=None)
    assert replace(page, name, {"label": "x", "key": NEW_KEY}).status_code == 401
    assert store.get(name) == API_KEY


def test_actions_are_refused_during_maintenance(page, maintenance_flag):
    """Every action changes or reads a secret: the barrier refuses it (503)
    while an update installs."""
    name = api_key()
    maintenance_flag.write_text("Updating to 1.4.0\n")
    responses = [
        page.post(
            "/credentials/add/api_key/", {"label": "x", "key": NEW_KEY}, headers=FORM
        ),
        replace(page, name, {"label": "x", "key": NEW_KEY}),
        delete(page, name),
        reveal(page, name),
    ]
    for response in responses:
        assert response.status_code == 503
        assert response.json()["error"] == "maintenance"
    assert store.get(name) == API_KEY and len(credentials.listing()) == 1


# ---- The credential's own page ---------------------------------------------------


def test_the_credential_page_shows_facts_slots_and_actions(page):
    """Its facts as the Stored table shows them, its slots, Replace,
    Delete and Reveal; a way back (UI-R-002); never the value."""
    name = service_account()
    slots.bind("groups", "google.directory", name, actor=ME)
    response = page.get(url(name))
    body = text(response)
    assert "<h1>Workspace account</h1>" in body
    assert '<li><a href="/credentials/">Credentials</a></li>' in body
    assert 'href="/credentials/" aria-current="page"' in body
    assert f"Service account: {SERVICE_ACCOUNT['client_email']}" not in body
    assert SERVICE_ACCOUNT["client_email"] in body and "admin@parish.org" in body
    assert credentials.fingerprint(store.get(name)) in body
    assert "google.directory</code> (Google Groups (off))" in body
    assert f'href="{url(name, "replace")}"' in body
    assert (
        f'data-dialog-open="delete-dialog-{credentials_page.escape_id(name)}"' in body
    )
    assert "data-reveal-secret" in body and 'data-reveal-seconds="60"' in body
    assert leaked(PRIVATE_KEY.encode(), body) == []
    assert leaked(KEY_BODY.encode(), body) == []


def test_reveal_waits_for_a_fresh_authentication(page):
    """Within 5 minutes of a step-up's fresh authentication: "Reveal"
    first. Older: "Sign in again to reveal" first, a link to the sign-in
    page's step-up that comes back to this page."""
    name = api_key()
    body = text(page.get(url(name)))
    assert re.search(r'<div data-reveal-step="ready">', body)
    assert re.search(r'<div data-reveal-step="signin" hidden>', body)
    assert "Reveal API key" in body
    reauth_age(page, 6 * 60)
    body = text(page.get(url(name)))
    assert re.search(r'<div data-reveal-step="signin">', body)
    assert re.search(r'<div data-reveal-step="ready" hidden>', body)
    step = body.split('<div data-reveal-step="signin">')[1].split("</div>")[0]
    assert "<form" not in step
    link = re.search(r'<a class="btn" href="([^"]+)" id="reveal-sign-in">', step)
    target = urlsplit(html.unescape(link[1]))
    assert target.path == "/sign-in/"
    assert parse_qs(target.query) == {"next": [url(name)], "reauth": ["1"]}


def test_an_ordinary_sign_in_does_not_open_reveal(page):
    """Reveal never rests on the session's sign-in time: a session just
    signed in, with no step-up, is offered "Sign in again to reveal"."""
    session = page.session
    del session[sessions.REAUTH_AT]
    session[sessions.SIGNED_IN_AT] = time.time()
    session.save()
    name = api_key()
    assert re.search(r'<div data-reveal-step="signin">', text(page.get(url(name))))
    assert reveal(page, name).status_code == 403


def test_the_credential_page_keeps_form_action_self(page):
    """UI-S-001: Sign in again is a link, so the credential page, unlike
    the sign-in page, allows forms to submit to this site only."""
    IdentityProvider(kind="google", client_id="client-id").save()
    name = api_key()
    policy = page.get(url(name))["Content-Security-Policy"]
    (directive,) = [d.strip() for d in policy.split(";") if "form-action" in d]
    assert directive == "form-action 'self'"


def test_an_oauth_client_and_an_unreadable_record_never_reveal(page):
    """UI-R-013: Reveal unavailable with its reason; no reveal step."""
    name = oauth()
    body = text(page.get(url(name)))
    assert "data-reveal-secret" not in body
    assert re.search(
        r'aria-disabled="true" aria-describedby="reveal-reason-reason"', body
    )
    assert (
        "OAuth credentials can&#x27;t be revealed; use Replace to change the "
        "client secret." in body
    )
    key = api_key()
    row = Credential.objects.get(name=key)
    # Flip a bit, so the ciphertext always changes (a fixed byte is a
    # no-op when the last byte already has that value).
    spoiled = bytearray(row.ciphertext)
    spoiled[-1] ^= 0x01
    row.ciphertext = bytes(spoiled)
    row.save()
    body = text(page.get(url(key)))
    assert "data-reveal-secret" not in body
    assert html.escape(credentials.UNREADABLE) in body


def test_a_signed_in_administrator_steps_up_and_comes_back(client, network, idp):
    """The Sign in again link: the sign-in page's step-up from a signed-in
    browser asks for a fresh authentication, and a fresh ``auth_time``
    opens Reveal, back on the credential's page."""
    from .oidc import google_claims
    from .test_signin import allow, configure, finish

    configure()
    allow()
    finish(client, network, idp, google_claims())
    name = api_key()
    assert 'id="reveal-sign-in"' in text(client.get(url(name)))
    query = step_up(client, network, idp, url(name), int(time.time()))
    assert (query["max_age"], query["prompt"]) == ("0", "select_account")
    body = text(client.get(url(name)))
    assert re.search(r'<div data-reveal-step="ready">', body)
    assert "You confirmed who you are at" in body
    assert reveal(client, name).json() == {"value": API_KEY}


def step_up(client, network, idp, back, auth_time):
    """Follow "Sign in again to reveal" to the provider and back with a
    token carrying ``auth_time``; return the query sent to the provider."""
    from .oidc import google_claims

    page = text(client.get("/sign-in/", {"next": back, "reauth": "1"}))
    assert 'name="reauth" value="1"' in page and f'name="next" value="{back}"' in page
    response = client.post("/sign-in/start/", {"next": back, "reauth": "1"})
    query = {k: v[0] for k, v in parse_qs(urlsplit(response["Location"]).query).items()}
    claims = google_claims(nonce=query["nonce"], auth_time=auth_time)
    network.response = {"access_token": "access", "id_token": idp.token(claims)}
    response = client.get(
        "/sign-in/google/callback/", {"code": "c", "state": query["state"]}
    )
    assert (response.status_code, response["Location"]) == (302, back)
    return query


def test_a_step_up_with_no_fresh_auth_time_says_why(client, network, idp):
    """The provider gave no fresh ``auth_time``: signed in, back on the
    page, Reveal still closed, and the page and a Reveal attempt say why."""
    from .test_signin import allow, configure

    configure()
    allow()
    name = api_key()
    step_up(client, network, idp, url(name), int(time.time()) - 3600)
    body = text(client.get(url(name)))
    assert re.search(r'<div data-reveal-step="signin">', body)
    assert html.escape(credential_actions.UNCONFIRMED) in body
    response = reveal(client, name)
    assert response.status_code == 403
    assert response.json()["message"] == credential_actions.UNCONFIRMED


@pytest.mark.parametrize("kind", ["google", "entra"])
def test_the_entra_hint_follows_the_unconfirmed_sentence_on_entra_only(page, kind):
    """Entra sends ``auth_time`` only when the app registration enables
    that optional claim: on an Entra install, the page and a refused
    Reveal follow the PM's sentence, unchanged and first, with the hint;
    on Google, neither has it."""
    from .test_signin import configure

    configure(kind)
    name = api_key()
    session = page.session
    session.pop(sessions.REAUTH_AT, None)
    session[sessions.REAUTH_UNCONFIRMED] = True
    session.save()
    body = text(page.get(url(name)))
    unconfirmed = html.escape(credential_actions.UNCONFIRMED)
    hint = html.escape(credential_actions.ENTRA_HINT)
    message = reveal(page, name).json()["message"]
    if kind == "entra":
        assert re.search(
            rf"{re.escape(unconfirmed)}</span>"
            rf'<span id="reveal-unconfirmed-reason" data-line-part="reason"></span>'
            rf'</span></p><p class="help" id="reveal-hint">{re.escape(hint)}</p>',
            body,
        )
        assert (
            message
            == f"{credential_actions.UNCONFIRMED} {credential_actions.ENTRA_HINT}"
        )
    else:
        assert unconfirmed in body
        assert hint not in body and 'id="reveal-hint"' not in body
        assert message == credential_actions.UNCONFIRMED


# ---- Reveal ------------------------------------------------------------------------


def test_reveal_answers_the_value_once_audited_and_not_stored(page):
    """A recent sign-in: the value, in JSON, marked no-store; audited with
    the label only."""
    name = api_key()
    response = reveal(page, name)
    assert response.status_code == 200
    assert response.json() == {"value": API_KEY}
    assert "no-store" in response["Cache-Control"]
    (record,) = audits("credential.revealed")
    assert (record.actor, record.target, record.outcome) == (ME, name, "ok")
    assert record.details == {"label": "ParishSoft key"}
    assert leaked(API_KEY.encode(), json.dumps(record.details), record.target) == []


def test_reveal_after_an_old_sign_in_is_refused_and_audited(page):
    """403 not_recent, no value, no-store; audited as refused."""
    name = api_key()
    reauth_age(page, 6 * 60)
    response = reveal(page, name)
    assert response.status_code == 403
    assert response.json()["error"] == "not_recent"
    assert "no-store" in response["Cache-Control"]
    assert leaked(API_KEY.encode(), text(response)) == []
    (record,) = audits("credential.revealed")
    assert record.outcome == "refused" and record.details["reason"] == "not_recent"


def test_reveal_never_shows_oauth_tokens(page):
    """An OAuth client is not revealable: no secret and no token, ever."""
    name = oauth()
    response = reveal(page, name)
    assert response.status_code == 400 and response.json()["error"] == "not_revealable"
    for secret in (CLIENT_SECRET, ACCESS, REFRESH):
        assert leaked(secret.encode(), text(response)) == []
    assert audits("credential.revealed")[0].details["reason"] == "not_revealable"


def test_reveal_of_an_unreadable_record_is_refused(page):
    """Its key is gone or it was altered: 400 unreadable, audited."""
    name = api_key()
    row = Credential.objects.get(name=name)
    # Flip a bit, so the ciphertext always changes (a fixed byte is a
    # no-op when the last byte already has that value).
    spoiled = bytearray(row.ciphertext)
    spoiled[-1] ^= 0x01
    row.ciphertext = bytes(spoiled)
    row.save()
    response = reveal(page, name)
    assert response.status_code == 400 and response.json()["error"] == "unreadable"
    assert audits("credential.revealed")[0].details["reason"] == "unreadable"


def test_reveal_is_a_post_for_the_helper_only(page):
    """Never a GET; a browser's own POST goes back to the page without it."""
    name = api_key()
    assert page.get(url(name, "reveal")).status_code == 405
    response = reveal(page, name, headers={})
    assert (response.status_code, response["Location"]) == (303, url(name))
    assert leaked(API_KEY.encode(), text(response)) == []
    assert not audits("credential.revealed")


def test_reveal_logs_nothing_of_the_request_or_answer(page, caplog):
    """Nothing logs the value, the answer or the request body, at any level."""
    name = api_key()
    with caplog.at_level(logging.DEBUG):
        reveal(page, name)
        reauth_age(page, 600)
        reveal(page, name)
    assert leaked(API_KEY.encode(), caplog.text) == []


# ---- Delete ------------------------------------------------------------------------


def test_delete_is_refused_while_the_core_uses_it(page):
    """UI-R-013: the core's slot is always on. The row's Delete is
    unavailable with the reason in words; a POST is refused (400) under
    the lock too, nothing changes, and the refusal is audited."""
    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ME)
    body = text(page.get("/credentials/"))
    row = stored_row(body, "ParishSoft key")
    element = credentials_page.escape_id(name)
    reason = html.escape(
        "Can't delete: Sync itself (the ParishSoft connection) uses it. Choose "
        "another credential for its slot first."
    )
    assert re.search(
        rf'id="delete-{element}" aria-disabled="true"[^>]*title="{re.escape(reason)}"'
        rf'[^>]*aria-describedby="delete-reason-{element}"',
        row,
    )
    assert f'id="delete-reason-{element}">ParishSoft key: {reason}</p>' in body
    assert f'id="delete-dialog-{element}"' not in body
    response = delete(page, name)
    assert response.status_code == 400
    assert status_words(response) == "Not deleted."
    found = dialog(text(response), name)
    assert 'data-dialog-show data-opened-by="delete-' in found
    assert (
        "Nothing was deleted: Sync itself (the ParishSoft connection) uses it now."
        in found
    )
    assert re.search(r'id="delete-confirm-[^"]+"[^>]*aria-disabled="true"', found)
    assert store.get(name) == API_KEY and slots.bindings()
    (record,) = audits("credential.deleted")
    assert record.outcome == "refused"
    assert record.details == {
        "label": "ParishSoft key",
        "reason": "in_use",
        "in_use": [{"module": "core", "slot": "parishsoft"}],
    }


def test_delete_is_refused_while_an_enabled_module_uses_it(page):
    """A module that is on: "<module title> (on)", with turning it off as a
    way forward; the credential's own page says so too."""
    name = service_account()
    slots.bind("groups", "google.directory", name, actor=ME)
    turn_on("groups")
    reason = html.escape(
        "Can't delete: Google Groups (on) uses it. Choose another credential "
        "for its slot first, or turn the module off."
    )
    assert reason in text(page.get("/credentials/"))
    body = text(page.get(url(name)))
    assert '<p class="status-line cred-reason" id="delete-reason-' in body
    assert reason in body
    with pytest.raises(credentials.InUse):
        credentials.delete(name, actor=ME)
    response = delete(page, name, headers=PAGE)
    assert response.status_code == 400
    assert store.get(name) is not None


def test_delete_of_a_credential_bound_only_to_off_modules_unbinds_them(page):
    """The dialog names each off module's slot it empties; Delete removes
    the bindings and the record in one transaction, audits each unbinding
    by name, and the Stored table comes back without the row (the Slots
    region beside it). Turned on later, the module's slot is missing."""
    name = service_account()
    slots.bind("groups", "google.directory", name, actor=ME)
    body = text(page.get("/credentials/"))
    found = dialog(body, name)
    assert "Delete “Workspace account”?" in found
    assert (
        'Also removes it from:</p>\n      <ul class="cred-delete-slots"><li>Google '
        'Groups (off), slot <code class="cred-slot">google.directory</code></li>'
    ) in found
    assert f'name="version" value="{delete_version_of(name)}"' in found
    response = delete(page, name)
    assert response.status_code == 200
    assert status_words(response) == (
        "Deleted “Workspace account”. These slots have no credential now: "
        "google.directory."
    )
    body = text(response)
    assert "Workspace account" not in body.split("<template")[0]
    assert 'id="stored-table"' in body and "data-inplace-focus" in body
    assert '<template data-inplace-also="slots-region">' in body
    assert credentials.listing() == [] and slots.bindings() == {}
    (record,) = audits("credential.deleted")
    assert (record.outcome, record.target) == ("ok", name)
    assert record.details == {
        "label": "Workspace account",
        "unbound": [{"module": "groups", "slot": "google.directory"}],
    }
    turn_on("groups")
    assert slots.status("groups", "google.directory") == slots.SlotStatus(slots.NOT_SET)
    slot_row = re.search(
        r'<code class="cred-slot">google.directory</code>.*?</tr>',
        text(page.get("/credentials/")),
        re.S,
    ).group(0)
    assert "Not set" in slot_row
    assert "Needed: what uses it fails until it is set" in slot_row


def test_an_unused_credential_deletes_from_its_own_page(page):
    """No slot uses it: the dialog says so; deleting from its page leaves a
    notice that takes focus and links back (its page is gone)."""
    name = api_key()
    body = text(page.get(url(name)))
    assert "No slot uses it." in dialog(body, name)
    response = delete(page, name, headers=PAGE)
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "credential-region"
    body = text(response)
    assert "“ParishSoft key” was deleted" in body and "data-inplace-focus" in body
    assert 'data-inplace-status="credential-status"' in body
    assert page.get(url(name)).status_code == 404
    response = delete(page, api_key("Other", "ps-other-key-77"), headers={})
    assert (response.status_code, response["Location"]) == (303, "/credentials/")


def test_an_out_of_date_delete_shows_what_it_would_do_now(page):
    """UI-R-004: a slot bound since the dialog was drawn: 409, nothing
    deleted, the dialog back open naming the slots now, under the current
    version, so Delete again applies."""
    name = api_key()
    old = delete_version_of(name)
    from .fake_module import slots as fake

    fake.CONTACT.credentials["api"] = slots.Slot(("api_key",), "Contact API")
    try:
        slots.bind("contact", "api", name, actor="other@example.org")
        response = delete(page, name, version=old)
        assert response.status_code == 409
        assert status_words(response) == credential_actions.DELETE_OUT_OF_DATE
        found = dialog(text(response), name)
        assert "data-dialog-show" in found and "This page is out of date" in found
        assert "Constant Contact (off), slot" in found
        assert store.get(name) == API_KEY
        (record,) = audits("credential.deleted")
        assert (record.outcome, record.actor, record.target) == ("refused", ME, name)
        assert record.details == {"label": "ParishSoft key", "reason": "out_of_date"}
        assert_no_value_audited("credential.deleted", API_KEY)
        assert delete(page, name).status_code == 200
    finally:
        del fake.CONTACT.credentials["api"]
    assert credentials.listing() == []


def test_a_delete_of_a_credential_gone_meanwhile_says_so(page):
    """Deleted by someone else: 409, the region's notice says so."""
    name = api_key()
    version = delete_version_of(name)
    credentials.delete(name, actor="other@example.org")
    response = delete(page, name, version=version)
    assert response.status_code == 409
    assert "someone deleted that credential already" in text(response)
    assert delete(page, name, version=version, headers=PAGE).status_code == 409
    # The other administrator's delete, then both of these refusals.
    records = audits("credential.deleted")
    assert [(r.outcome, r.actor) for r in records] == [
        ("ok", "other@example.org"),
        ("refused", ME),
        ("refused", ME),
    ]
    for record in records[1:]:
        assert record.target == name
        assert record.details == {"label": "", "reason": "gone"}
    assert_no_value_audited("credential.deleted", API_KEY)


# ---- Reconnect -------------------------------------------------------------------


def test_reconnect_shows_only_for_a_kind_with_a_connect_address(page, monkeypatch):
    """No real kind has a connect flow (#2221 adds one): no Reconnect. A
    made-up OAuth kind with one gets the link, in its row and its page."""
    name = oauth()
    assert "Reconnect" not in text(page.get("/credentials/"))
    assert "Reconnect" not in text(page.get(url(name)))
    import dataclasses

    hooked = dataclasses.replace(
        kinds.KINDS["oauth"], connect_url=lambda n: f"https://cc.example/auth?c={n}"
    )
    monkeypatch.setitem(kinds.KINDS, "oauth", hooked)
    target = f"https://cc.example/auth?c={name}"
    row = stored_row(text(page.get("/credentials/")), "Constant Contact")
    assert f'<a class="btn btn-sm" href="{target}">Reconnect' in row
    assert f'href="{target}"' in text(page.get(url(name)))


# ---- last used -----------------------------------------------------------------------


def test_reveal_replace_and_a_refused_delete_are_not_uses(page):
    """``last_used_at`` records jobs' reads only: Reveal, Replace and a
    refused Delete leave it as it was."""
    name = api_key()
    slots.bind("core", "parishsoft", name, actor=ME)
    when = datetime(2026, 11, 29, 17, 30, tzinfo=UTC)
    Credential.objects.filter(name=name).update(last_used_at=when)
    assert reveal(page, name).status_code == 200
    assert replace(page, name, {"label": "K", "key": NEW_KEY}).status_code == 200
    assert delete(page, name).status_code == 400
    assert Credential.objects.get(name=name).last_used_at == when


# ---- Never a secret (UI-R-017, UI-S-004) -----------------------------------------


def test_no_action_answer_holds_a_secret_but_the_reveal(page, monkeypatch):
    """Every page and answer of 5b (the page, the credential page, the Add
    and Replace forms and their refused, out-of-date and saved answers, the
    Delete dialog and its answers) holds no stored value or secret part in
    any encoding; the Reveal answer holds exactly its value and no other
    secret (an OAuth client reveals nothing); the audit records hold none."""
    key = api_key()
    sa = service_account()
    contact = oauth()
    slack = save("slack_token", {"token": SLACK}, "Slack")
    store.put(IdentityProvider.CLIENT_SECRET, IDP_SECRET)
    slots.bind("core", "parishsoft", key, actor=ME)
    slots.bind("groups", "google.directory", sa, actor=ME)
    secrets = [
        API_KEY,
        SLACK,
        PRIVATE_KEY,
        KEY_BODY,
        CLIENT_SECRET,
        ACCESS,
        REFRESH,
        IDP_SECRET,
        NEW_KEY,
    ]
    values = [store.get(name) for name in (key, sa, contact, slack)]

    def refuse(value):
        """The provider refuses, naming nothing."""
        raise kinds.CheckFailed("Refused.")

    pages = [
        text(page.get("/credentials/")),
        text(page.get("/credentials/", headers=STORED)),
        text(page.get("/credentials/add/")),
    ]
    for name in (key, sa, contact, slack):
        pages += [text(page.get(url(name))), text(page.get(url(name), headers=PAGE))]
        pages.append(text(page.get(url(name, "replace"))))
    for kind in kinds.KINDS:
        pages.append(text(page.get(f"/credentials/add/{kind}/")))
    # Refused, out of date and saved answers of Add and Replace, with the
    # secrets typed in.
    pages.append(
        text(
            page.post(
                "/credentials/add/api_key/", {"label": "", "key": NEW_KEY}, headers=FORM
            )
        )
    )
    pages.append(
        text(
            page.post(
                "/credentials/add/oauth/",
                {"label": "x", "client_id": "", "client_secret": CLIENT_SECRET},
                headers=FORM,
            )
        )
    )
    pages.append(
        text(replace(page, key, {"label": "K", "key": NEW_KEY}, version="old"))
    )
    with monkeypatch.context() as patch:
        patch.setitem(kinds.CHECKS, "slack_token", refuse)
        pages.append(text(replace(page, slack, {"label": "S", "token": SLACK})))
    pages.append(
        text(
            replace(
                page,
                sa,
                {
                    "label": "W",
                    "key_json": json.dumps(SERVICE_ACCOUNT),
                    "subject": "a@b.org",
                },
            )
        )
    )
    pages.append(
        text(
            page.post(
                "/credentials/add/api_key/",
                {"label": "N", "key": NEW_KEY},
                headers=FORM,
            )
        )
    )
    # Delete: refused, out of date, done; from the table and the page.
    pages.append(text(delete(page, key)))
    pages.append(text(delete(page, slack, version="old")))
    pages.append(text(delete(page, slack, headers=PAGE)))
    pages.append(text(delete(page, contact)))
    # Reveal: refused answers hold nothing.
    pages.append(text(reveal(page, contact)))
    reauth_age(page, 600)
    pages.append(text(reveal(page, key)))
    for secret in [*values, *secrets]:
        assert leaked(secret.encode(), *pages) == [], secret[:8]

    reauth_age(page, 0)
    answer = reveal(page, key)
    assert answer.json() == {"value": API_KEY}
    assert "no-store" in answer["Cache-Control"]
    for secret in [*values, *secrets]:
        if secret != API_KEY:
            assert leaked(secret.encode(), text(answer)) == [], secret[:8]
    details = json.dumps([r.details for r in AuditRecord.objects.all()])
    for secret in [*values, *secrets, store.get(key), store.get(sa)]:
        assert leaked(secret.encode(), details) == [], secret[:8]
