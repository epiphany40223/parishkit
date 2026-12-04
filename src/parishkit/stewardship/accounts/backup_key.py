"""Set or replace the public key backups are sealed to, from the Admin portal.

Backups are sealed to an ML-KEM-1024 public key whose private key the parish
keeps on its own computer (#2548; see ``backup_sealing``). The operator
installs the first public key as the ``backup_data`` file; this page lets
an Administrator store a replacement as the one setting of the key-less
``backup_key`` integration, which every later backup seals to (#198).

A pasted key is admitted by the one parser (operations specification,
"Admitted public keys"), which refuses a private key first, and then only
after the Administrator proves they hold its private key: the page
encapsulates a fresh secret to it, and they paste back the short code of
that secret which the fixed ``openssl`` command prints on their own
computer. The code's keyed hash and the pasted key's stored form, encrypted
under a server key, travel in the page's signed intent, so nothing unproved
is stored here and nothing pasted is ever shown back. The change itself
is an ordinary configuration request: its intake audit is written in the
same transaction, the configuration installer applies it, and the
activation records a security event that every Administrator is told about.
"""

import base64
import secrets
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from django.core import signing
from django.shortcuts import render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables
from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

from parishkit.stewardship.backup_sealing import (
    KEY_REFUSALS,
    CodeRefused,
    KeyRefused,
    SealError,
    parse_public_key,
    parse_stored_key,
    public_text,
    read_code,
    seal_proof,
)
from parishkit.stewardship.backup_sealing import (
    # Re-exported (the redundant alias says so): the page's key limit, read
    # from this module beside MAX_FIELD and MAX_KEY_TEXT.
    MAX_PUBLIC_KEY as MAX_PUBLIC_KEY,
)
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    unexpected_fields,
    with_default_code,
)

from . import admin_navigation
from .admin_editing import confirm, editable_configuration, form_action, sign_preview
from .request_admission import historical_record_id

TARGET = "backup_key"
LABEL = _("Backup encryption key")
SALT = "stewardship-backup-key-preview-v1"
PROOF_SALT = "stewardship-backup-key-proof-v1"
# Long enough to reach the key machine, short enough that a stolen page or
# session is not a standing authority to change the key.
PROOF_SECONDS = 900

WRONG_CODE = _(
    "That code does not match. Either the private key you used is not the "
    "pair of the public key you pasted (openssl prints no error for a wrong "
    "key), or the challenge changed while it was copied. Check that you ran "
    "the command in the new key folder, with its stewardship-backup.key, and "
    "copy the challenge again with Copy challenge; or choose Start over and "
    "paste that folder's public key."
)
CODE_FORMAT = _(
    "Paste the 16-character code the command printed: digits 0 to 9 and letters a to f."
)
CODE_OPENSSL_FAILED = _(
    "openssl did not open the challenge: this is the code the command prints "
    "after an error. Look at the error above the code in the terminal (a "
    "wrong passphrase, a challenge that was not copied, or a terminal outside "
    "the key folder), then try again from step 2."
)
# PROOF_SECONDS, in the reader's words.
EXPIRED = _(
    "This code has expired: a code works for 15 minutes after Continue. "
    "Choose Start over and paste the public key again, then copy the new "
    "challenge."
)

# A typed code is short; anything longer is not one. A pasted public key has
# its own limit (``MAX_PUBLIC_KEY``, from the operations specification),
# checked by the parser after it has looked for a private key in the whole
# text, which only the request's own size limit bounds. pk-admin reads at
# most ``MAX_KEY_TEXT`` bytes of a public key file plus one (its wrapper's
# PUBLIC_KEY_LIMIT): far more than any private key's base64 (an ML-KEM-1024
# key OpenSSL wrote in its default form is about 6,500 characters), so the
# parser still names a pasted private key, PEM or bare base64, before the
# length (#2548). A signed intent carries the key's encrypted stored form
# (about 2,900 characters) and the challenge (2,092).
MAX_FIELD = 200
MAX_KEY_TEXT = 16384
MAX_INTENT = 8192


@dataclass(frozen=True)
class KeyStatus:
    """Which key the next backup seals to, as far as the web can tell.

    ``source`` is "configured" (set on this page), "installed" (the file the
    operator installed; its fingerprint is the newest backup's) or "unknown"
    (installed by hand and no backup has run yet).
    """

    source: str
    fingerprint: str | None
    public_key: str | None = None
    backup_at: datetime | None = None


def configured_key(configuration):
    """The ``backup_key`` record in the applied configuration, or None."""
    for record in configuration.active_configuration.canonical_document["sections"].get(
        "integrations", []
    ):
        if record["values"]["kind"] == TARGET:
            return record
    return None


def key_status(configuration):
    """Describe the key in use: the configured one, else the newest backup's."""
    record = configured_key(configuration)
    if record is not None:
        text = record["values"]["settings"]["public_key"]
        return KeyStatus(
            "configured", parse_stored_key(text).fingerprint, public_key=text
        )
    from parishkit.stewardship.jobs.backup_models import BackupRun

    newest = (
        BackupRun.objects.order_by("-completed_at", "-id")
        .values_list("recipient_fingerprint", "completed_at")
        .first()
    )
    if newest is None:
        return KeyStatus("unknown", None)
    return KeyStatus("installed", newest[0], backup_at=newest[1])


def _proof(nonce, code):
    """The code's keyed hash; the server key keeps it from being guessed offline."""
    return salted_hmac(PROOF_SALT, f"{nonce}:{code}", algorithm="sha256").hexdigest()


def _box():
    """The server-keyed box that hides the pasted text inside the intent."""
    key = salted_hmac(PROOF_SALT + "-box", "key", algorithm="sha256").digest()
    return SecretBox(key)


class KeyChangeRefused(ValueError):
    """A pasted key the page refuses: ``args`` are (message, error code)."""

    @property
    def code(self):
        return self.args[1]


@sensitive_variables("text")
def check_new_key(text, status):
    """Admit a pasted public key for proof; return its Recipient.

    The one parser's refusals, in the operations specification's order
    ("Admitted public keys", a private key first, whatever its length),
    then, on the page and in ``pk-admin`` only, the key already in use
    (``key_in_use``). Each is a ``KeyChangeRefused`` with the list's words
    and stable error code, which never quote the text.
    """
    try:
        recipient = parse_public_key(text)
    except KeyRefused as error:
        raise KeyChangeRefused(str(error), error.code) from None
    if recipient.fingerprint == status.fingerprint:
        raise KeyChangeRefused(KEY_REFUSALS["key_in_use"], "key_in_use")
    return recipient


def start_proof(actor, configuration, recipient):
    """Encapsulate a new secret to the key; return (challenge, signed intent).

    The secret's code is kept only as a keyed hash, in the intent; the
    secret itself is dropped at once.
    """
    challenge, code = seal_proof(recipient)
    nonce = secrets.token_hex(16)
    sealed = _box().encrypt(public_text(recipient).encode("ascii"))
    intent = signing.dumps(
        {
            "actor": str(actor.identity),
            "base": configuration.active_configuration.digest,
            # Encrypted: nothing unproved leaves this intent readable.
            "key": base64.b64encode(sealed).decode("ascii"),
            "fingerprint": recipient.fingerprint,
            "nonce": nonce,
            "proof": _proof(nonce, code),
            # Kept so a mistyped code can be tried again against the same
            # challenge; only the private key opens it.
            "challenge": challenge,
        },
        salt=PROOF_SALT,
    )
    return challenge, intent


def load_intent(actor, configuration, intent, *, expiring=True):
    """Open a signed intent that belongs to this Administrator and settings.

    It cannot be replayed by someone else, across another settings change or
    after ``PROOF_SECONDS`` (``signing.SignatureExpired``). ``expiring=False``
    skips only the age check, to draw an expired challenge again with its
    refusal; the signature, Administrator and settings are still checked.
    """
    max_age = PROOF_SECONDS if expiring else None
    value = signing.loads(intent, salt=PROOF_SALT, max_age=max_age)
    if value["actor"] != str(actor.identity):
        raise PermissionError("The key check belongs to another Administrator.")
    if value["base"] != configuration.active_configuration.digest:
        raise StaleRecordError("The settings changed; start the key change again.")
    return value


def finish_proof(actor, configuration, intent, code):
    """Check the pasted code; return the proved key text.

    Raises ``CodeRefused`` with ``code_format``, ``code_openssl_failed``
    (the code the fixed commands print when openssl failed) or
    ``code_mismatch``. The key is decrypted only once the code matches, so
    an unproved paste never leaves the intent's ciphertext.
    """
    value = load_intent(actor, configuration, intent)
    typed = read_code(code)
    if not constant_time_compare(_proof(value["nonce"], typed), value["proof"]):
        raise CodeRefused("code_mismatch")
    return proved_key(value)


def proved_key(value):
    """Decrypt the key of an intent whose proof passed."""
    try:
        sealed = base64.b64decode(value["key"], validate=True)
        text = _box().decrypt(sealed).decode("ascii")
        if parse_stored_key(text).fingerprint != value["fingerprint"]:
            raise ValueError
    except (ValueError, CryptoError, SealError):
        raise ValueError("Invalid key change intent.") from None
    return text


def _patch(configuration, record, text):
    """Add the ``backup_key`` record, or replace its key."""
    if record is not None:
        return [
            {
                "operation": "update",
                "section": "integrations",
                "id": record["id"],
                "values": {"settings": {"public_key": text}},
            }
        ]
    return [
        {
            "operation": "add",
            "section": "integrations",
            "id": historical_record_id(configuration.active_configuration.pk, TARGET)
            or str(uuid4()),
            "values": {
                "kind": TARGET,
                "settings": {"public_key": text},
                "credential_fingerprint": None,
            },
        }
    ]


def _render(request, configuration, *, status=200, codes=(), **context):
    """The key page: the key in use, and whichever step of a change is next.

    ``codes`` are a refusal's closed error codes for the refusal log, after
    the status's own (#1444).
    """
    # Pasting and proving a new key are the first step of the change (#196).
    admin_navigation.place(request, flow="change", step="edit")
    # A refusal shows at its field and in the page's error summary, which
    # the page script focuses on load so it is announced (#563).
    errors = [
        {"message": context[name], "field_id": field_id}
        for name, field_id in (
            ("key_error", "backup-key-public"),
            ("code_error", "backup-key-code"),
        )
        if context.get(name)
    ]
    response = render(
        request,
        "stewardship/backup-key.html",
        {
            "label": LABEL,
            "breadcrumb_label": LABEL,
            "current": key_status(configuration),
            "errors": errors,
            # Every step posts to, and the review dialog's Apply redraws
            # from, the page's own address (#750).
            "page_url": reverse("admin:integration_settings", args=[TARGET]),
            **context,
        },
        status=status,
    )
    if status == 400:
        response.stewardship_safe_error = True
        # The refusal log's codes for this page's own refusal (#1444).
        with_default_code(response, *codes)
    return response


def _field(request, name, limit=MAX_FIELD):
    """One bounded posted text field."""
    value = request.POST.get(name, "")
    if len(value) > limit:
        raise ValueError("Invalid key change fields.")
    return value


def review_change(service, configuration, actor, text):
    """The review of a proved key: ``(before, after, token)``.

    ``before`` is the fingerprint of the key in use (None when it is not
    known yet), ``after`` the proved key's and ``token`` the signed preview
    the confirmation takes. The resulting configuration is built first, so
    a change the configuration refuses is refused here. The page's review
    and ``pk-admin integration backup-key preview`` both call this, so they
    cannot drift.
    """
    record = configured_key(configuration)
    patch = _patch(configuration, record, text)
    base = service.store.active()
    if base is None or base.digest != configuration.active_configuration.digest:
        raise StaleRecordError("The applied configuration changed.")
    from .request_patch import build_candidate

    build_candidate(base, patch, candidate_id=uuid4())
    token = sign_preview(
        actor=actor, configuration=configuration, patch=patch, salt=SALT
    )
    return (
        key_status(configuration).fingerprint,
        parse_stored_key(text).fingerprint,
        token,
    )


def _review(request, service, configuration, actor, text):
    """The review dialog's answer to a proved code: the key change to apply.

    ``integration-review.html``'s compact review (#750): the old and new key
    fingerprints, and the signed preview the dialog's Apply posts back to
    this page. It is a fragment the dialog shows, never a page of its own.
    """
    before, after, token = review_change(service, configuration, actor, text)
    return render(
        request,
        "stewardship/integration-review.html",
        {
            "kind": "backup_key",
            "target": TARGET,
            "label": LABEL,
            "changes": [
                {
                    "label": _("Key fingerprint"),
                    "before": before or _("Not known yet"),
                    "after": after,
                }
            ],
            "preview": token,
        },
    )


def backup_key_page(request, service, actor):
    """Show the key page, or take one step of a key change.

    - GET shows the key in use and the field for a new public key.
    - ``challenge`` checks the pasted key and shows its sealed code.
    - ``preview`` checks the typed code and answers the review dialog with
      the change to apply (#750).
    - ``confirm`` records the configuration request, like any settings
      change.
    """
    configuration = editable_configuration(service)
    if request.method != "POST":
        return _render(request, configuration)
    action = request.POST.get("action")
    if action == "confirm":
        form_action(request.POST, preview_fields=set())
        return confirm(
            request,
            service,
            actor,
            salt=SALT,
            current_scope=lambda service: (editable_configuration(service), None),
        )
    if action == "challenge":
        allowed = {"action", "csrfmiddlewaretoken", "public_key"}
        if set(request.POST) - allowed:
            raise unexpected_fields(request.POST, allowed=allowed)
        status = key_status(configuration)
        try:
            # No field limit of its own: the parser looks for a private key
            # in the whole text (the request's size limit bounds it) before
            # it checks MAX_PUBLIC_KEY.
            recipient = check_new_key(request.POST.get("public_key", ""), status)
        except KeyChangeRefused as error:
            return _render(
                request,
                configuration,
                status=400,
                codes=(error.code,),
                key_error=error.args[0],
            )
        challenge, intent = start_proof(actor, configuration, recipient)
        return _render(
            request,
            configuration,
            new_fingerprint=recipient.fingerprint,
            challenge=challenge,
            intent=intent,
        )
    form_action(request.POST, preview_fields={"intent", "code"})
    intent = _field(request, "intent", MAX_INTENT)
    try:
        text = finish_proof(actor, configuration, intent, _field(request, "code"))
    except signing.SignatureExpired:
        # Too late for this challenge: refused at the code like a wrong one,
        # in place, saying how to get a new challenge (#750). Its signature
        # was checked; only its age is not, to draw it again.
        return _refuse_code(
            request, configuration, actor, intent, "code_expired", expiring=False
        )
    except CodeRefused as error:
        # Show the same challenge again: its code is still the right one.
        return _refuse_code(request, configuration, actor, intent, error.code)
    return _review(request, service, configuration, actor, text)


# Each refusal of a pasted code: its closed error code and its words.
CODE_REFUSALS = {
    "code_format": CODE_FORMAT,
    "code_openssl_failed": CODE_OPENSSL_FAILED,
    "code_mismatch": WRONG_CODE,
    "code_expired": EXPIRED,
}


def _refuse_code(request, configuration, actor, intent, code, *, expiring=True):
    """The challenge drawn again with refusal ``code`` at the code field.

    Status 400, so the review dialog takes it as a field refusal: the dialog
    stays shut and the change region's status line says why (#750). The
    refusal log records ``code`` after the status's own.
    """
    value = load_intent(actor, configuration, intent, expiring=expiring)
    return _render(
        request,
        configuration,
        status=400,
        codes=(code,),
        new_fingerprint=value["fingerprint"],
        challenge=value["challenge"],
        intent=intent,
        code_error=CODE_REFUSALS[code],
    )
