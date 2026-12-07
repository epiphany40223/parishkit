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
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables
from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

from parishkit import __version__
from parishkit.stewardship.backup_sealing import (
    DATE_PLACEHOLDER,
    KEY_ALGORITHM_REFUSAL,
    KEY_COMMANDS,
    KEY_REFUSALS,
    PROOF_COMMANDS,
    CodeRefused,
    KeyRefused,
    SealError,
    mac_form,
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
from parishkit.stewardship.deployment import DeploymentProfile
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
# The backup runbook's key change steps, whose commands are the page's,
# character for character, so an Administrator can compare them. {ref} is
# a git ref: the running release's tag, or main (runbook_url).
RUNBOOK_URL = (
    "https://github.com/epiphany40223/parishkit/blob/{ref}/docs/guides/"
    "stewardship-backup-runbook.md#replacing-the-key"
)
# Release tags are stewardship-vX.Y.Z (tools/release_tags.py's TAG_PREFIX;
# this page first shipped after the old vX.Y.Z tags ended at v1.23.0).
RELEASE_TAG_PREFIX = "stewardship-v"
RELEASE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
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

# The New public key text area has no pattern of its own: the page's gate
# refuses, in the browser and before anything is sent, what the parser
# refuses as a private key before the length (operations specification,
# "Admitted public keys", rules 1 and 2), each with its own words, in the
# parser's order:
#   1. ``PRIVATE KEY`` anywhere, in any case;
#   2. base64 alone (no PEM lines), with more base64 characters than the
#      old one-line key, whose words the server has. The browser cannot
#      decode it to tell a private key, so it refuses every such text: the
#      server admits none (a public key has its PEM lines), and every
#      ML-KEM private key is longer (116 characters in the seed form).
# Each is a whole-text pattern, compiled with the "v" flag in the browser,
# where "/" and "-" are escaped inside a class; a test reads them in Python.
BARE_KEY_LIMIT = 44
KEY_FIELD_PRIVATE = _(
    "This is a PRIVATE key. Never paste a private key into any web page. It "
    "was not sent. Clear this field and paste the public key "
    "(stewardship-backup.pub) instead."
)
KEY_FIELD_BARE = _(
    "This has no -----BEGIN and -----END lines, and it may be a PRIVATE key. "
    "Never paste a private key into any web page. It was not sent. Clear this "
    "field and paste all the lines of the public key (stewardship-backup.pub)."
)
KEY_FIELD_REFUSALS = (
    (
        r"[\s\S]*[Pp][Rr][Ii][Vv][Aa][Tt][Ee] [Kk][Ee][Yy][\s\S]*",
        KEY_FIELD_PRIVATE,
    ),
    (
        rf"\s*(?:[A-Za-z0-9+\/=]\s*){{{BARE_KEY_LIMIT + 1},}}",
        KEY_FIELD_BARE,
    ),
)

# Every refusal New public key's reserved error line can show: the gate's
# two, and each of the server's. The page stacks an invisible copy of each
# in the line, so it keeps the height of the longest at any width, and a
# long refusal going never moves Continue.
KEY_ERROR_SIZES = (
    KEY_FIELD_PRIVATE,
    KEY_FIELD_BARE,
    *KEY_REFUSALS.values(),
    # The longest name of the closed list is ML-KEM-1024's own length.
    KEY_ALGORITHM_REFUSAL.format(name="ML-KEM-1024"),
)

# The key computers the page offers, which differ only in how a command
# names ``openssl`` and how the proof reads the challenge. Linux is the
# default and the fallback when the browser's platform is neither.
COMPUTERS = (
    ("mac", _("Mac")),
    ("windows", _("Windows (Git Bash)")),
    ("linux", _("Linux")),
)


def every_form(command):
    """A command's two forms: its Mac form, and its Windows and Linux one.

    The Windows and Linux forms are the same text, except the proof's. An
    equal pair (a command without ``openssl``) is one form for all.
    """
    mac = mac_form(command)
    if mac == command:
        return ((("mac", "windows", "linux"), command),)
    return ((("mac",), mac), (("windows", "linux"), command))


@dataclass(frozen=True)
class Command:
    """One fixed command (or the challenge) as the page shows it, with Copy.

    ``pieces`` are its text around each ``DATE_PLACEHOLDER``, so the page
    can put today's date between them (the browser's own date, filled in
    by its script). ``computers`` names the kinds of computer it is for:
    the page shows a command only for the chosen one (all of them when it
    is empty), and its script swaps them in place. ``challenge`` marks the
    challenge line, which is data to copy, never to paste: it gets its own
    caption, a dashed box and a "Copy challenge" button, where a command's
    button says "Copy command" (Impeccable critique of #2560, finding 2).
    ``label`` says which command the button copies, in visually hidden text
    after the visible words, so the button's name ("Copy command for step
    3") always starts with what it shows (WCAG 2.5.3), also once it shows
    "Copied command": no aria-label hides that change from a screen reader,
    which hears it from a polite live region too.
    """

    id: str
    pieces: tuple
    label: str = ""
    challenge: bool = False
    computers: str = ""


def _commands(name, command, label):
    """The page's ``Command`` of each of a fixed command's forms."""
    forms = every_form(command)
    return tuple(
        Command(
            name if len(forms) == 1 else f"{name}-{computers[0]}",
            tuple(text.split(DATE_PLACEHOLDER)),
            label,
            computers=" ".join(computers) if len(forms) > 1 else "",
        )
        for computers, text in forms
    )


# The making commands are one step's two choices, so their names say which
# choice (the passphrase one is not shown on Windows).
_MAKE_LABELS = {
    "make": _("without a passphrase"),
    "make_passphrase": _("with a passphrase"),
}
# The rest of each Copy button's name after its visible "Copy command".
_STEP_LABELS = {
    "version": _("for step 2"),
    "form": _("for step 4"),
    "fingerprint": _("for step 5"),
    "show": _("for step 6"),
    "folder": _("that goes back to the key folder"),
}


def page_commands():
    """The page's fixed commands by name (operations "Fixed commands").

    Each value is the tuple of a command's forms (one for each kind of
    computer it differs on), each exactly the runbook's text; only the
    date in the key folder's name varies, and the challenge is shown as
    data, never in a command.
    """
    commands = {
        name: _commands(
            f"backup-key-{name.replace('_', '-')}", text, _MAKE_LABELS[name]
        )
        for name, text in KEY_COMMANDS.items()
        if name in _MAKE_LABELS
    }
    commands |= {
        name: _commands(f"backup-key-{name}", KEY_COMMANDS[name], label)
        for name, label in _STEP_LABELS.items()
    }
    # The proof: each computer's own command, from the clipboard, and from
    # challenge.txt.
    for name, computers, label in (
        ("macos", ("mac",), _("for a Mac")),
        ("git_bash", ("windows",), _("for Windows")),
    ):
        commands[name] = (
            Command(
                f"backup-key-{name.replace('_', '-')}",
                (PROOF_COMMANDS[name],),
                label,
                computers=" ".join(computers),
            ),
        )
    commands["file"] = (
        Command(
            "backup-key-file-mac",
            (PROOF_COMMANDS["macos_file"],),
            _("that reads challenge.txt"),
            computers="mac",
        ),
        Command(
            "backup-key-file",
            (PROOF_COMMANDS["file"],),
            _("that reads challenge.txt"),
            computers="windows linux",
        ),
    )
    # On Linux the file command is the route itself, so it is shown in the
    # steps rather than in the disclosure the other computers have: the
    # same text, in a box of its own.
    commands["file_linux"] = Command(
        "backup-key-file-linux",
        (PROOF_COMMANDS["file"],),
        _("that reads challenge.txt"),
    )
    return commands


def challenge_command(challenge, box="backup-key-challenge"):
    """The challenge line in a box of its own, with Copy; None without one.

    The challenge is data the Administrator copies after pasting a command,
    never part of one (operations specification, "Proving the private key").
    ``box`` names the element: the challenge is shown in more than one
    place, once for each route.
    """
    if not challenge:
        return None
    return Command(box, (challenge,), challenge=True)


def runbook_url(version=__version__):
    """The runbook link at the running release's tag, or at main (#2612).

    The threat model compares the page's commands with the runbook at the
    deployed release (operations specification, "The page supplies shell
    commands to the key machine"), so a production deployment, which runs
    a release image, links the tag of its version: ``parishkit.__version__``,
    the version System health shows. The release workflow requires
    pyproject.toml's version to equal the tag, and a test keeps
    ``__version__`` equal to it. A pre-launch checkout build deployed by
    tools/stewardship-dev-deploy.sh runs the production profile too, so it
    links the tag of its last version bump, which may not exist yet. Any
    other profile (development, test, the LOCAL laptop environment) runs a
    build of whatever checkout it was given, which has no tag of its own,
    so it links main; so does a version that is not a plain release
    number, or a process with no recorded profile.
    """
    profile = getattr(settings, "STEWARDSHIP_DEPLOYMENT_PROFILE", None)
    release = profile == DeploymentProfile.PRODUCTION and RELEASE_VERSION.fullmatch(
        version
    )
    return RUNBOOK_URL.format(ref=RELEASE_TAG_PREFIX + version if release else "main")


def page_context(challenge=None):
    """What the page's steps draw besides the key in use and the change.

    The fixed commands, the challenge's boxes, the date in the key folder's
    name (the server's until the page's script puts the browser's own in
    its place), the kinds of computer, the key field's limit, browser gate
    and error-line sizes, the code's error-line sizes, and the runbook link.
    """
    return {
        "commands": page_commands(),
        "challenge_command": challenge_command(challenge),
        "challenge_linux": challenge_command(challenge, "backup-key-challenge-linux"),
        "challenge_file": challenge_command(challenge, "backup-key-challenge-file"),
        "computers": COMPUTERS,
        "today": timezone.localdate().isoformat(),
        # MAX_KEY_TEXT, not the key limit: a pasted private key, even as
        # bare base64, reaches the parser whole and is named as one.
        "max_key_text": MAX_KEY_TEXT,
        "key_refusals": json.dumps(
            [[pattern, str(message)] for pattern, message in KEY_FIELD_REFUSALS]
        ),
        "key_error_sizes": KEY_ERROR_SIZES,
        # The code's reserved error line keeps the room of its longer
        # refusal, so neither moves the buttons under it (#2548).
        "code_error_sizes": tuple(CODE_REFUSALS.values()),
        "runbook_url": runbook_url(),
    }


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


def unconfirmed_change():
    """The newest backup, while a key change it shows still needs its proof.

    ``(id, fingerprint)`` of the newest backup while a backup in the
    key-change window changed the key and nobody has confirmed opening a
    backup made at or after that change (``jobs.backup_health.key_change``,
    which skips confirmed changes), else None (#2637). The page offers "I opened the
    newest backup with the kept private key" only then. A few small reads,
    in their own transaction because the check reads the database's clock.
    """
    from django.db import transaction

    from parishkit.stewardship.jobs.backup_health import key_change
    from parishkit.stewardship.jobs.backup_models import BackupRun

    with transaction.atomic():
        if key_change() is None:
            return None
        return (
            BackupRun.objects.order_by("-completed_at", "-id")
            .values_list("id", "recipient_fingerprint")
            .first()
        )


def confirm_opened(actor_id, parish_id, backup, *, record_more=None):
    """Record that the newest backup was opened with the kept private key.

    ``backup`` is the newest backup's ID as the page (or ``pk-admin
    integration backup-key confirm-opened``) showed it. Only while a key
    change still needs its proof and ``backup`` is still the newest backup
    is ``backup_key_opened`` recorded, naming that backup as its subject;
    the scheduler's next collection then stops counting every change up to
    that backup, whatever key each switched to, and resolves the incident,
    which sends nothing (#2637). Nothing then waits, so a repeated
    confirmation records nothing. Returns the backup's key fingerprint, or
    None when the page was stale and nothing was recorded. ``record_more``
    (the command's own event) runs in the same transaction, only when the
    event is recorded. Two Administrators confirming at once may each
    record one, which is harmless.
    """
    from django.db import transaction

    from parishkit.stewardship.audit.schemas import Action, ActorKind
    from parishkit.stewardship.audit.services import record_action

    with transaction.atomic():
        pending = unconfirmed_change()
        if pending is None or str(pending[0]) != str(backup):
            return None
        record_action(
            Action.BACKUP_KEY_OPENED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor_id,
            subject_id=pending[0],
            parish_id=parish_id,
        )
        if record_more is not None:
            record_more()
    return pending[1]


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
            # The newest backup while its key change still needs the proof
            # (#2637): the page then offers to confirm it.
            "unconfirmed": unconfirmed_change(),
            "errors": errors,
            **page_context(context.get("challenge")),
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
    - ``opened`` records that the newest backup was opened with the kept
      private key, ending its key change's incident (#2637).
    """
    configuration = editable_configuration(service)
    if request.method != "POST":
        return _render(request, configuration)
    action = request.POST.get("action")
    if action == "opened":
        allowed = {"action", "csrfmiddlewaretoken", "backup"}
        if set(request.POST) - allowed:
            raise unexpected_fields(request.POST, allowed=allowed)
        fingerprint = confirm_opened(
            actor.identity,
            configuration.active_configuration.parish.pk,
            _field(request, "backup"),
        )
        # The key in use is drawn again; its status line says what was
        # recorded, or that the page was out of date and nothing was.
        return _render(
            request,
            configuration,
            opened=fingerprint,
            opened_stale=fingerprint is None,
        )
    if action == "confirm":
        form_action(request.POST, preview_fields=set())
        # The backup key change is a privileged action (admin-automation
        # spec, "Fresh-gated actions from the command line"): an automation
        # session applying it through this page records its notice and
        # needs --yes, as the integration settings' Apply does.
        return confirm(
            request,
            service,
            actor,
            salt=SALT,
            current_scope=lambda service: (editable_configuration(service), None),
            privileged=True,
            # Replacing the backup key is a policy change (admin-automation
            # spec, "Notifications").
            policy_change=True,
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
    stays shut and the code's own error line, under the field, says why
    (#750, #2548). The refusal log records ``code`` after the status's own.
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
