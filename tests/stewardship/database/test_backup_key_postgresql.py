"""Replacing the backup encryption key from the Admin portal (#198) on real SQL."""

import re
from html import unescape
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import transaction

from parishkit.stewardship import backup, backup_sealing
from parishkit.stewardship.accounts.backup_key import key_status
from parishkit.stewardship.accounts.policy_models import PolicySecurityEvent
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole

from ..backup_keys import (
    private_key,
    private_pem,
    proof_code,
    public_pem,
    stored,
)
from ..policy_factory import address
from .auth_builders import signed_in, stale_sign_in
from .campaign_builders import change
from .task_logins import task_login
from .test_admin_navigation_postgresql import STEPS, flow_steps
from .test_backup_offsite_postgresql import apply
from .test_backup_postgresql import (
    backup_login,
    recorded,
)
from .test_integration_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)
URL = "/admin/system/integrations/backup_key/"


def keypair(number=0):
    """A throwaway ML-KEM-1024 pair: (private key, its public key's PEM text)."""
    private = private_key(number)
    return private, public_pem(private)


def field(response, name):
    """A hidden field's value, as the browser would submit it."""
    match = re.search(rf'name="{name}" value="([^"]+)"', response.content.decode())
    return unescape(match.group(1))


def challenge_of(response):
    """The challenge line the page shows: 2,092 base64 characters."""
    found = re.search(
        r'<code id="backup-key-challenge"><output name="challenge" aria-live="off">'
        r"([A-Za-z0-9+/]{2091}=)</output></code>",
        response.content.decode(),
    )
    return found.group(1)


def configured(store):
    """The applied backup_key settings, if any."""
    return [
        item["values"]["settings"]
        for item in store.active().document()["sections"]["integrations"]
        if item["values"]["kind"] == "backup_key"
    ]


def replace_key(browser, private, public, *, code=None):
    """Paste the key, prove it with the private key and return the review."""
    page = post(browser, URL, {"action": "challenge", "public_key": public})
    assert page.status_code == 200, page.content
    proof = proof_code(challenge_of(page), private)
    return post(
        browser,
        URL,
        {
            "action": "preview",
            "intent": field(page, "intent"),
            "code": code or proof,
        },
    )


def test_admin_replaces_the_key_after_proving_the_private_key(auth_service, google):
    """Paste, prove, review, confirm: the next backup's key, audited and shown."""
    store = auth_service.store
    browser, _ = signed_in()
    index = browser.get("/admin/system/integrations/").content
    assert b'href="/admin/system/integrations/backup_key/">Backup' in index
    # The operator's key is proved by the first backup sealed to it (#3419).
    assert b'data-state-badge="unused"' in index
    page = browser.get(URL)
    assert page.status_code == 200
    assert b"No backup has run yet" in page.content
    # Pasting and proving the key is the first step of the change (#196).
    assert flow_steps(page.content) == (STEPS, "Make changes")
    assert b"Keep the old private key" in page.content
    # Once a backup has run, the page names the key it used.
    recorded(recipient_fingerprint="d" * 16)
    index = browser.get("/admin/system/integrations/").content
    assert b'data-state-badge="installed"' in index
    assert ("d" * 16).encode() in browser.get(URL).content
    private, public = keypair()
    # Not a key, and the current key itself, are refused before any proof.
    bad = post(browser, URL, {"action": "challenge", "public_key": "{not a key}"})
    assert bad.status_code == 400 and b"not one whole public key" in bad.content
    assert b"{not a key}" not in bad.content
    # The refusal log records the list's stable code (#2548).
    assert bad.stewardship_default_codes == ("invalid", "key_incomplete")
    # Each refusal is shown at its field, not as a notice (#563).
    assert b'id="backup-key-public_error"><li>This is not one whole' in bad.content
    assert b'aria-describedby="backup-key-public-help backup-key-public_error"' in (
        bad.content
    )
    # The focused error summary links to the field (#563).
    assert b'<a href="#backup-key-public">This is not one whole' in bad.content
    assert b"data-error-summary" in bad.content
    # A wrong code shows the same challenge again and saves nothing.
    wrong = replace_key(browser, private, public, code="0000-0000-0000-0000")
    assert wrong.status_code == 400 and b"does not match" in wrong.content
    assert challenge_of(wrong)
    # A code that is not one, and the code openssl's failure prints, say so.
    for typed, sentence, refused_code in (
        ("3f9a", b"Paste the 16-character code", "code_format"),
        (
            backup_sealing.FAILED_CODE,
            b"openssl did not open the challenge",
            "code_openssl_failed",
        ),
    ):
        refused = replace_key(browser, private, public, code=typed)
        assert refused.status_code == 400 and sentence in refused.content
        assert refused.stewardship_default_codes == ("invalid", refused_code)
    assert b'aria-invalid="true" aria-describedby="backup-key-code-error"' in (
        wrong.content
    )
    assert b'<a href="#backup-key-code">That code does not match' in wrong.content
    # The refusal log records why, after the status's own code (#1444).
    assert wrong.stewardship_default_codes == ("invalid", "code_mismatch")
    # A challenge made for this key is answered with another key's code (no
    # error, implicit rejection) and refused as a mismatch.
    other, _ = keypair(1)
    page = post(browser, URL, {"action": "challenge", "public_key": public})
    mistaken = post(
        browser,
        URL,
        {
            "action": "preview",
            "intent": field(page, "intent"),
            "code": proof_code(challenge_of(page), other),
        },
    )
    assert mistaken.status_code == 400
    assert mistaken.stewardship_default_codes == ("invalid", "code_mismatch")
    review = replace_key(browser, private, public)
    assert review.status_code == 200, review.content
    # The review is the review dialog's answer (#750), never a page: the
    # compact review of the fingerprints with the signed preview.
    assert b"data-review-answer" in review.content and b"<html" not in review.content
    assert b'data-review-title="Replace the backup encryption key?"' in review.content
    assert b'name="preview"' in review.content
    assert b'name="intent"' not in review.content
    fingerprint = backup_sealing.parse_public_key(public).fingerprint
    assert fingerprint.encode() in review.content
    assert b"keep it until they have all been deleted" in review.content
    assert not ConfigurationChangeRequest.objects.exists()
    response = post(
        browser, URL, {"action": "confirm", "preview": field(review, "preview")}
    )
    request = ConfigurationChangeRequest.objects.get()
    # The intake audit entry is written with the request itself.
    assert AuditEvent.objects.filter(
        event_type="config_request_staged", subject_id=request.pk
    ).exists()
    apply(store, response)
    assert AuditEvent.objects.filter(
        event_type="config_request_applied", subject_id=request.pk
    ).exists()
    # The status sits under the key's own page, by name.
    status = browser.get(response["Location"]).content
    assert f'<li><a href="{URL}">Backup encryption key</a></li>'.encode() in status
    assert f'<a href="{URL}">Return to Backup encryption key</a>'.encode() in status
    assert configured(store) == [{"public_key": stored(private)}]
    shown = browser.get(URL).content
    assert fingerprint.encode() in shown and b"Set on this page" in shown
    # No backup has used the new key yet, whatever the old one sealed (#3419).
    index = browser.get("/admin/system/integrations/").content
    assert b'data-state-badge="unused"' in index
    # The backup profile seals the next set to it.
    with backup_login(), transaction.atomic():
        assert backup.configured_recipient().fingerprint == fingerprint
        # And it can compare the active version on both sides (#3805).
        files, database = backup.active_versions(
            SimpleNamespace(paths={"authority": store.root})
        )
        assert files == database == store.active().version_id
    # A second replacement updates the same record rather than adding one.
    private2, public2 = keypair(2)
    apply(
        store,
        post(
            browser,
            URL,
            {
                "action": "confirm",
                "preview": field(replace_key(browser, private2, public2), "preview"),
            },
        ),
    )
    assert configured(store) == [{"public_key": stored(private2)}]
    # Pasting the in-use key again, or its private half, is refused.
    again = post(browser, URL, {"action": "challenge", "public_key": public2})
    assert again.status_code == 400 and b"already the backup" in again.content
    assert again.stewardship_default_codes == ("invalid", "key_in_use")
    leaked = private_pem(private2)
    refused = post(browser, URL, {"action": "challenge", "public_key": leaked})
    assert refused.status_code == 400 and b"PRIVATE key" in refused.content
    assert leaked.splitlines()[1].encode() not in refused.content
    # Every Administrator is told: the home page's security events name the
    # change, who made it and both key IDs, audited like a widened rule.
    events = PolicySecurityEvent.objects.filter(kind="backup_key_replaced")
    assert [(e.before_roles, e.after_roles) for e in events.order_by("created_at")] == [
        (["d" * 16], [fingerprint]),
        ([fingerprint], [backup_sealing.parse_public_key(public2).fingerprint]),
    ]
    assert (
        AuditEvent.objects.filter(
            event_type="policy_security_event", subject_id__in=events.values("id")
        ).count()
        == 2
    )
    home = browser.get("/admin/").content.decode()
    assert "Backup encryption key replaced" in home
    # The key IDs are not on the page in any markup (no Technical details
    # panes, #2199); the event rows asserted above and the alert email
    # (test_security_content) carry them.
    assert fingerprint not in home


def private_texts():
    """A private key as each likely paste: PKCS#8, PKCS#1, encrypted, bare.

    Bare base64 comes as the ML-KEM-1024 key's, in the seed form (116
    characters) and in OpenSSL's default form (over the length limit and
    unreadable by cryptography, still named a private key first), on one
    line and in 64-character lines (operations "Admitted public keys",
    rules 1 to 3).
    """
    from ..backup_keys import FIXTURES

    private = private_key(3)
    plain = private_pem(private)
    encrypted = private_pem(private, b"a passphrase")
    bare = "\n".join(plain.splitlines()[1:-1])
    default = (FIXTURES / "throwaway-default-form.key").read_text()
    bare_default = "\n".join(default.splitlines()[1:-1])
    assert len(bare_default) > 4096
    return (
        plain,
        encrypted,
        bare,
        bare.replace("\n", ""),
        bare_default,
        bare_default.replace("\n", ""),
        default,
    )


def test_a_pasted_private_key_is_refused_and_never_shown_back(auth_service, google):
    """The likelier mistake, the new pair's private key, never reaches the page.

    Every form is refused first, whatever its length (operations
    "Admitted public keys"): no challenge is drawn, no intent carries it,
    and the page never shows a line of it back.
    """
    browser, _ = signed_in()
    for text in private_texts():
        refused = post(browser, URL, {"action": "challenge", "public_key": text})
        assert refused.status_code == 400 and b"PRIVATE key" in refused.content
        assert refused.stewardship_default_codes == ("invalid", "key_private")
        assert b'name="intent"' not in refused.content
        for line in text.splitlines():
            if "PRIVATE KEY" not in line:
                assert line[:40].encode() not in refused.content


def test_an_old_sign_in_proves_reviews_and_confirms_a_key(auth_service, google):
    """A sign-in older than five minutes replaces the key end to end (#1547)."""
    store = auth_service.store
    browser, _ = signed_in()
    private, public = keypair()
    stale_sign_in()
    review = replace_key(browser, private, public)
    assert review.status_code == 200
    fingerprint = backup_sealing.parse_public_key(public).fingerprint
    assert fingerprint.encode() in review.content
    apply(
        store,
        post(browser, URL, {"action": "confirm", "preview": field(review, "preview")}),
    )
    assert configured(store) == [{"public_key": stored(private)}]


def test_a_review_confirms_after_the_sign_in_ages(auth_service, google):
    """Time at the key machine between review and confirm costs nothing."""
    store = auth_service.store
    browser, _ = signed_in()
    private, public = keypair()
    review = replace_key(browser, private, public)
    stale_sign_in()
    apply(
        store,
        post(browser, URL, {"action": "confirm", "preview": field(review, "preview")}),
    )
    assert configured(store) == [{"public_key": stored(private)}]


def test_a_proof_is_bound_to_its_administrator_and_settings(auth_service, google):
    """A forged, stale or tampered intent is refused and records nothing."""
    store = auth_service.store
    browser, _ = signed_in()
    private, public = keypair()
    page = post(browser, URL, {"action": "challenge", "public_key": public})
    intent = field(page, "intent")
    code = proof_code(challenge_of(page), private)
    forged = post(
        browser, URL, {"action": "preview", "intent": intent + "x", "code": code}
    )
    assert forged.status_code == 400
    extra = post(
        browser,
        URL,
        {"action": "preview", "intent": intent, "code": code, "public_key": public},
    )
    assert extra.status_code == 400
    version = store.active()
    record = version.document()["sections"]["parish"][0]
    change(
        store,
        version,
        uuid4(),
        [
            {
                "operation": "update",
                "section": "parish",
                "id": record["id"],
                "values": {"name": "Changed Parish"},
            }
        ],
    )
    stale = post(browser, URL, {"action": "preview", "intent": intent, "code": code})
    assert stale.status_code == 409
    refusal = stale.json()["refusal"]
    assert "changed after you pasted the public key" in refusal["message"]
    assert refusal["message"].endswith("was not changed this time.")
    assert refusal["fix"].endswith("paste the same public key again.")
    # Only the parish-name change above was ever requested.
    assert ConfigurationChangeRequest.objects.count() == 1


def test_an_expired_code_is_refused_at_the_code(auth_service, google, monkeypatch):
    """A code checked after its challenge expired is the code field's
    refusal in its own words (#750): the same challenge drawn again, status
    400, nothing requested; a tampered intent is still the generic refusal."""
    from parishkit.stewardship.accounts import backup_key

    browser, _ = signed_in()
    private, public = keypair()
    page = post(browser, URL, {"action": "challenge", "public_key": public})
    intent = field(page, "intent")
    monkeypatch.setattr(backup_key, "PROOF_SECONDS", -1)
    code = proof_code(challenge_of(page), private)
    expired = post(browser, URL, {"action": "preview", "intent": intent, "code": code})
    assert expired.status_code == 400
    assert b"This code has expired" in expired.content
    assert b"Choose Start over and paste the public key again" in expired.content
    assert re.search(
        rb'id="backup-key-code-error"[^>]*>This code has expired', expired.content
    )
    assert challenge_of(expired) == challenge_of(page)
    assert expired.stewardship_default_codes == ("invalid", "code_expired")
    assert not ConfigurationChangeRequest.objects.exists()
    forged = post(
        browser, URL, {"action": "preview", "intent": intent + "x", "code": code}
    )
    assert forged.status_code == 400 and b"This code has expired" not in forged.content


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_the_backup_key_page_is_admin_only(auth_service, google, role):
    """Readers cannot see or start a key change."""
    change(
        auth_service.store,
        auth_service.store.active(),
        uuid4(),
        [
            {
                "operation": "add",
                "section": "login_rules",
                **address("reader@example.org", roles=(role,)),
            }
        ],
    )
    google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    _, public = keypair()
    assert browser.get(URL).status_code == 403
    response = post(browser, URL, {"action": "challenge", "public_key": public})
    assert response.status_code == 403


def test_the_web_reads_the_newest_backup_key_and_nothing_else():
    """The page's fallback fingerprint comes from the backup record (read only)."""
    recorded(recipient_fingerprint="f" * 16)
    configuration = SimpleNamespace(
        active_configuration=SimpleNamespace(canonical_document={"sections": {}})
    )
    with task_login(ServiceRole.WEB, exact=True), transaction.atomic():
        status = key_status(configuration)
    assert (status.source, status.fingerprint) == ("installed", "f" * 16)
