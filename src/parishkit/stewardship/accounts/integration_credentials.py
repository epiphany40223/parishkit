"""Save a replacement integration key from its settings page, in one step.

The Administrator pastes the key on the integration's own page. This module
seals it for the target's isolated installer and, in the same web request,
records the configuration request that will select it. The installer checks
the key with the provider and installs it; the running consumer acknowledges
it (see ``credential_runtime.acknowledge_rotations``); the configuration
installer then applies the selection, which it holds while the replacement is
still in progress. Nobody has to recreate a container or run a command.

The page shows one plain-language line about the latest change. Request
states and fingerprints stay in the audit log and the technical status page.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid5

from django.db import transaction
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from parishkit.config import ConfigError
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.audit.schemas import Action, ActorKind
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.service_boundaries import ALLOWED_SECRETS
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import UserFacingStale

from .configuration_requests import _status, record_request
from .integration_selection import (
    NOT_KEY_SCOPE,
    SELECTION_NAMESPACE,
    abandoned,
    authentication_scope,
    integration_records,
    selection_key,
)
from .metrics_credentials import credential_receipt
from .policy import Capability, allows
from .privileged_actions import sealed_secret_request
from .provider_models import ProviderValidationContext
from .request_models import ConfigurationChangeRequest
from .request_patch import OPTIONAL_INTEGRATIONS, credential_request_schema
from .secret_models import SECRET_PENDING, SecretReplacementRequest
from .secret_requests import _now, cancel_secret_request, initial_staging_reference
from .sessions import authenticated_admin, record_policy_change, sign_in_instant
from .setup_credentials import admit_candidate

PENDING_CONFIGURATION = ("staged", "validating", "prepared", "yaml_activated")
# The installer and consumer have this long to finish before rollback.
STAGING_LIFETIME = timedelta(hours=1)

# What stops while a new key is installed but not selected: every consumer
# compares the installed file with the selected fingerprint (#307 M1).
STOPPED = {
    "parishsoft": _("ParishSoft refreshes are stopped"),
    "google_workspace": _("email is held and not sent"),
    "slack": _("Slack alerts are not sent"),
}

# Why a new key was refused by its provider. A ParishSoft key for another
# organization is refused for good too (#1492), but the installer records
# that cause (#1495) and the page says it instead (MISMATCHED). The
# organization is chosen once, in setup (#1554), so only the key is checked.
FAILED = {
    "parishsoft": _(
        "ParishSoft did not accept the new API key. Check the key, then try again."
    ),
    # The relay causes (#2541) are listed too: a relay that refuses this
    # server reads the same as a refused key, and replacing the key would
    # not fix it.
    "google_workspace": _(
        "Google did not accept the new service-account key for the delegated "
        "mailbox, or the Google Workspace SMTP relay refused it. Check that the "
        "key belongs to the service account with domain-wide delegation. Then "
        "check the SMTP relay service in the Google Admin console (Apps, Google "
        "Workspace, Gmail, Routing): it may not be turned on, the public IP "
        "address of this server may not be listed, or the delegated mailbox may not "
        "be a registered user in your domain. A relay change can take up to 24 "
        "hours to apply. Then try again."
    ),
    "slack": _(
        "Slack did not accept the new bot token for this channel. Check that "
        "the app is installed and invited to the channel, then try again."
    ),
}


@dataclass(frozen=True)
class CredentialSummary:
    """The one line an Administrator needs about the latest key change."""

    kind: str
    at: datetime
    message: str
    request_id: UUID


def original_selection(row):
    """The selection request the key's own save recorded, if there is one."""
    return ConfigurationChangeRequest.objects.filter(
        actor_id=row.requested_by_id, request_key=selection_key(row.pk)
    ).first()


def _adds(row):
    """True when the key's own save recorded adding the integration."""
    original = original_selection(row)
    return original is not None and original.patch[0]["operation"] == "add"


def _switching(row):
    """True while any configuration request selecting this key is still queued.

    That is the save's own selection request or a later **Finish switching**
    request, by any Administrator: each one sets the integration's
    fingerprint to the key's.
    """
    requests = ConfigurationChangeRequest.objects.filter(
        patch__contains=[
            {"values": {"credential_fingerprint": row.resulting_fingerprint}}
        ]
    ).select_related("base")
    return any(_status(request).state in PENDING_CONFIGURATION for request in requests)


def leftover_key(target):
    """The key file an unconfigured integration still has installed, or None.

    Removing an integration (Slack) removes only its settings; the installed
    file stays until a new key replaces it. That file is the latest key the
    installer applied for the target.
    """
    return (
        SecretReplacementRequest.objects.filter(target=target, state="applied")
        .order_by("-created_at", "-pk")
        .values_list("resulting_fingerprint", flat=True)
        .first()
    )


def _from_setup(row):
    """True for a key that the setup wizard installed."""
    return row.staging_reference == initial_staging_reference(row.pk)


def _was_selected(row):
    """True once a configuration request selected this key and was applied.

    Only requests made since the key was staged count: an older one selected
    the same key before the integration was removed (#3795). Setup records
    its request before its keys' rows, so for those any request counts.
    """
    requests = ConfigurationChangeRequest.objects.filter(
        patch__contains=[
            {"values": {"credential_fingerprint": row.resulting_fingerprint}}
        ]
    ).select_related("base")
    if not _from_setup(row):
        requests = requests.filter(created_at__gte=row.created_at)
    return any(_status(request).state == "applied" for request in requests)


def _with_saved_scope(current, saved):
    """``current`` settings with the key-scope ones ``saved`` with a key."""
    return current | {
        name: value for name, value in saved.items() if name not in NOT_KEY_SCOPE
    }


def _checked_settings(row, current):
    """``current`` settings with those ``row``'s key was checked with.

    Taken as text: the check holds ParishSoft's organization as a number. A
    Workspace check also holds the Outgoing email addresses, which are not
    saved with its key, so only the integration's own settings are taken.
    """
    context = ProviderValidationContext.objects.filter(request=row).first()
    checked = {} if context is None else context.settings
    return _with_saved_scope(
        current,
        {name: str(value) for name, value in checked.items() if name in current},
    )


def switch_patch(row, records):
    """The configuration patch that finishes switching to ``row``'s key.

    It selects the key on the current settings, so **Finish switching**
    recovers from a selection that failed, for example because another
    settings change was applied first, or was never recorded (#3795). Only
    the settings the key was checked with (such as the Slack channel) are
    carried over, merged onto the current settings, so a newer change to
    anything else (such as the refresh schedule) is kept. They are taken from
    the check, not from the key's own request, which names none when the save
    changed none: one changed since must be put back too. The caller, and
    later the installer, still require that the result is exactly what the
    key was checked with (``current_receipt``).

    When the save added the integration, the whole new record is added again,
    unless the key was in use and the integration was removed since: a
    removed integration comes back only with a newly pasted, checked key.
    """
    original = original_selection(row)
    if original is not None and original.patch[0]["operation"] == "add":
        if row.target in records:
            raise StaleRecordError("This integration was set up again since.")
        if _was_selected(row):
            raise StaleRecordError("This integration was removed since.")
        return [original.patch[0]]
    record = records.get(row.target)
    if record is None:
        raise StaleRecordError("This integration is no longer configured.")
    values = {"credential_fingerprint": row.resulting_fingerprint}
    current = record["values"]["settings"]
    merged = _checked_settings(row, current)
    if merged != current:
        values["settings"] = merged
    return [
        {
            "operation": "update",
            "section": "integrations",
            "id": record["id"],
            "values": values,
        }
    ]


# A ParishSoft key that authenticates but does not reach the configured
# organization (#1495). It may reach others (#1554), so the line says what is
# missing rather than "belongs to another organization", and names the
# organization "Name (ID)". The organization is chosen once, in setup, whose
# load is done before this page is reached, so the key must change.
MISMATCHED = _(
    "This key does not reach %(organization)s, whose data is loaded. Paste a "
    "key that reaches it."
)


def _mismatched(row):
    """True when the installer refused this key for another organization."""
    return AuditEvent.objects.filter(
        event_type=Action.CREDENTIAL_KEY_ORGANIZATION_MISMATCH.value,
        subject_id=row.pk,
    ).exists()


def _failed_message(target, row):
    """Name the one reason a failed key change was refused.

    Only a ParishSoft refusal can have the organization-mismatch cause, so
    other targets (and every other page) add no query for it. The
    organization is the loaded data's, named when the page renders (#1554).
    Setup's own load comes before this page, so nothing loaded is only a
    stand-in's case (a test or a reset local environment), said generally.
    """
    from parishkit.stewardship.source.organization_names import (
        loaded_organization_label,
    )

    if target != "parishsoft" or not _mismatched(row):
        return FAILED[target]
    label = loaded_organization_label() or _("the organization chosen in setup")
    return MISMATCHED % {"organization": label}


# How long a finished key change stays on its integration's settings page,
# unless an Administrator dismisses it sooner.
RESULT_VISIBLE = timedelta(hours=1)
# Finished outcomes an Administrator may dismiss; "pending" and "unselected"
# still need attention, so they keep showing.
DISMISSIBLE = ("updated", "failed")


def _settled_long_ago(at):
    """True when a key change finished ``at`` a time no longer shown."""
    return timezone.now() - at > RESULT_VISIBLE


def _dismissed(row):
    """True once any Administrator dismissed this key change's status line."""
    return AuditEvent.objects.filter(
        event_type=Action.CREDENTIAL_RESULT_DISMISSED.value, subject_id=row.pk
    ).exists()


def dismiss(target, record, request_id, *, actor_id, parish_id):
    """Hide a finished key change's status line for every Administrator.

    The dismissal is an audit event about the request, so nothing else needs
    to store it. Only the line the page currently shows can be dismissed, and
    only when it is a finished outcome: a stale page, a change that has since
    been superseded or one that still needs action records nothing. Returns
    whether the line was dismissed.
    """
    with transaction.atomic():
        latest = summary(target, record)
        if latest is None or latest.request_id != request_id:
            return False
        if latest.kind not in DISMISSIBLE:
            return False
        record_action(
            Action.CREDENTIAL_RESULT_DISMISSED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor_id,
            subject_id=request_id,
            parish_id=parish_id,
        )
    return True


def _saved_settings(row, current):
    """What became of the settings saved with the key already in use, and when.

    The first value is None when nothing is left to do, otherwise the state
    of those settings.

    When the same key is pasted again with a new mailbox or channel, the
    fingerprint in use says nothing about whether those settings applied
    (#3794), so their own selection request's state does. None when the save
    was applied, changed the key, changed no other setting or added the
    integration (the key being in use then says that it was added), and when
    the ``current`` settings hold the saved ones anyway, because the change
    was made again without the key.

    A save that stopped between staging its key and recording that request
    has none (#3795). The settings the key was checked with then say whether
    any were lost. A key that the setup wizard installed never has one, and
    setup applied its settings itself. The key's row does not hold the
    settings in use at the time, so a change made on purpose within the hour
    after such a save, when that save changed none, reads as a loss too.

    The time is when the save finished: the later of the key's and its
    settings' own. The settings can wait long after the key was accepted,
    while the configuration installer is stopped, or fail before it.
    """
    at = row.updated_at
    if row.expected_fingerprint != row.resulting_fingerprint:
        return None, at
    selection = original_selection(row)
    if selection is None:
        lost = not _from_setup(row) and _checked_settings(row, current) != current
        return ("unrecorded" if lost else None), at
    if (
        selection.patch[0]["operation"] != "update"
        or "settings" not in selection.patch[0]["values"]
    ):
        return None, at
    status = _status(selection)
    at = max(at, status.recorded_at)
    if status.state in PENDING_CONFIGURATION:
        return status.state, at
    saved = selection.patch[0]["values"]["settings"]
    made = status.state == "applied" or _with_saved_scope(current, saved) == current
    return (None if made else status.state), at


def _stops(row, in_use):
    """Whether an unfinished key change may have stopped its integration.

    Once the new key was tested, its file may be in place while the settings
    still name the key ``in_use``. The same key pasted again stops nothing,
    and nor does a first key: nothing uses it yet.
    """
    return in_use is not None and row.resulting_fingerprint not in (None, in_use)


def _abandoned_message(target, row, in_use):
    """Say that a key change was given up on, what stops, and what to do (#3795).

    The page doesn't follow this state, so it asks for a reload.
    """
    parts = [
        _("The key change did not finish within an hour, and it is not undone yet.")
    ]
    if _stops(row, in_use):
        parts.append(_("Until it is, %(stopped)s.") % {"stopped": STOPPED[target]})
    if target != "parishsoft":
        # Its mailbox or channel is saved with the key.
        parts.append(_("Nothing saved with the key was applied."))
    parts.append(
        _(
            "Ask the server operator now to check the part of Stewardship that "
            "installs keys for this integration. Then reload this page, and save "
            "the key again once it says that the change was undone."
        )
    )
    return " ".join(str(part) for part in parts)


def summary(target, record):
    """Describe the latest key change for ``target`` in plain language.

    ``record`` is the applied integration record, whose fingerprint shows
    whether an installed key is the one actually in use.
    """
    row = (
        SecretReplacementRequest.objects.filter(target=target)
        .order_by("-created_at", "-pk")
        .first()
    )
    if row is None:
        return None
    not_set_up = False
    if record["id"] is None and row.state == "applied" and not _switching(row):
        if _was_selected(row):
            # The integration was removed after this key was in use (Remove
            # Slack): nothing needs action, and the page offers setting it up
            # again. A key whose own "add" never applied still shows below.
            return None
        # Finish switching can only repeat a recorded add (``switch_patch``).
        not_set_up = not _adds(row)
    # A finished change is news for an hour (or until an Administrator
    # dismisses it), not forever; its history stays on the details page and
    # in the audit log. A key that is installed but not yet in use still
    # needs action, so it keeps showing.
    in_use = record["values"]["credential_fingerprint"] == row.resulting_fingerprint
    unapplied, settled_at = (
        _saved_settings(row, record["values"]["settings"])
        if row.state == "applied" and in_use
        else (None, row.updated_at)
    )
    waiting = unapplied in PENDING_CONFIGURATION
    needs_action = row.state == "applied" and not not_set_up and (not in_use or waiting)
    finished = row.state not in SECRET_PENDING and not needs_action
    if finished and (_settled_long_ago(settled_at) or _dismissed(row)):
        return None
    if row.state in SECRET_PENDING and abandoned(row, _now()):
        # Shown until the installer runs again and ends the change: no new key
        # can be staged before that.
        return CredentialSummary(
            "abandoned",
            row.expires_at,
            _abandoned_message(target, row, record["values"]["credential_fingerprint"]),
            row.pk,
        )
    if row.state in SECRET_PENDING:
        return CredentialSummary(
            "pending",
            row.created_at,
            _("Checking and installing the new key. This usually takes a minute."),
            row.pk,
        )
    if row.state == "applied":
        if in_use and unapplied is None:
            return CredentialSummary("updated", settled_at, _("Key updated."), row.pk)
        if in_use and not waiting:
            # Nothing is stopped, since the key in use is the installed one:
            # the settings only have to be saved again, if still wanted. They
            # may have been changed to something else since.
            return CredentialSummary(
                "failed",
                settled_at,
                _(
                    "The key was accepted, but the settings saved with it were "
                    "not applied. Make that change again if you still need it."
                ),
                row.pk,
            )
        if not_set_up:
            # Nothing is stopped, since nothing uses the key. Only Slack can
            # be missing here, and its page offers setting it up.
            return CredentialSummary(
                "failed",
                settled_at,
                _(
                    "The key was accepted, but Slack is not set up. Enter the "
                    "channel and the token again if you still want Slack alerts."
                ),
                row.pk,
            )
        if waiting or _switching(row):
            return CredentialSummary(
                "pending",
                row.created_at,
                _("The new key is installed. Switching to it now."),
                row.pk,
            )
        # The key is in place but nothing will select it: the automatic
        # switch failed (or never existed). Consumers refuse the mismatch, so
        # this needs action now, not later.
        return CredentialSummary(
            "unselected",
            row.updated_at,
            _(
                "The new key is installed, but switching to it did not finish, "
                "so %(stopped)s. Select Finish switching to the new key now."
            )
            % {"stopped": STOPPED[target]},
            row.pk,
        )
    if row.state == "expired":
        message = _(
            "The key change did not finish within an hour, so it was undone. Try again."
        )
        if target == "google_workspace":
            # A wrong clock leaves Google's key check without a verdict until
            # the deadline, and nothing else on the page names it (#4066).
            message = _(
                "The key change did not finish within an hour, so it was undone. "
                "Perhaps Google could not be reached, or this server's date and "
                "time are wrong. Ask the server operator to check the date and "
                "time, then try again."
            )
    elif row.state == "cancelled":
        message = _("The key change was cancelled.")
    else:
        message = _failed_message(target, row)
    return CredentialSummary("failed", row.updated_at, message, row.pk)


def changes_in_progress():
    """Integrations whose key change is still being checked or installed.

    The configuration installer holds each such key's selection request
    until the change finishes, and every later settings change waits behind
    it in the queue (#456 M4). The queue is not reordered: a later change
    shares the key's base settings, so whichever applies second fails, and
    failing the key's selection would stop its consumers. Admin pages say so
    instead (``admin_context``). One small indexed query. A change that the
    configuration installer gave up on (``abandoned``) holds nothing any more.
    """
    return sorted(
        row.target
        for row in SecretReplacementRequest.objects.filter(
            target__in=STOPPED, state__in=SECRET_PENDING
        )
        if not abandoned(row, _now())
    )


def unfinished_switches(configuration):
    """Integrations that an unfinished key change stops, by its line's kind.

    ``unselected``: the new key is installed, but the switch did not finish.
    ``abandoned``: the change was given up on, with its new key perhaps still
    in place (#3795). The Admin home page and the Integrations list say so,
    because their consumers are stopped or holding mail until somebody acts,
    and nobody may open the integration's own page for days. Normally one
    small query: the latest key change per integration, all already in use.
    """
    records = integration_records(configuration.active_configuration.canonical_document)
    latest = (
        SecretReplacementRequest.objects.filter(target__in=STOPPED)
        .order_by("target", "-created_at", "-pk")
        .distinct("target")
    )
    stuck = {}
    for row in latest:
        record = records.get(row.target)
        if row.state in SECRET_PENDING:
            in_use = record and record["values"]["credential_fingerprint"]
            if _stops(row, in_use) and abandoned(row, _now()):
                stuck[row.target] = "abandoned"
            continue
        if row.state != "applied" or (
            record is not None
            and record["values"]["credential_fingerprint"] == row.resulting_fingerprint
        ):
            continue
        unset = {"id": None, "values": {"credential_fingerprint": None}}
        line = summary(row.target, record or unset)
        if line is not None and line.kind == "unselected":
            stuck[row.target] = line.kind
    return stuck


def _current_base(service, intent):
    """The selected configuration file, if it is still the one saved against."""
    base = service.store.active()
    if base is None or base.digest != intent["base"]:
        raise StaleRecordError("The integration settings changed.")
    return base


class KeyClockBehind(UserFacingStale):
    """No key can be saved before ``until``, the last key change's time (#3795).

    ``until`` is not in the text, which can't show a time in the reader's own
    zone; the settings page's dialog draws it (``integration_views``).
    """

    def __init__(self, until):
        """Keep the time beside the reviewed text."""
        super().__init__(
            _(
                "The server's clock is behind the time when this integration's "
                "key was last saved, so a new key can't be saved yet."
            ),
            fix=_(
                "Ask the server operator to check the server's date and time. If "
                "they are right, wait until that time has passed."
            ),
        )
        self.until = until


def refuse_clock_set_back(target):
    """Refuse a new key while the database clock is behind the last key's save.

    The latest key change is the one with the latest time, so a key saved now
    would sort before the older one: its check would pass and its file would be
    installed, but its selection would be refused and the integration would
    stop (#3795). The refusal ends when the clock passes that time.
    """
    latest = (
        SecretReplacementRequest.objects.filter(target=target, created_at__gt=Now())
        .order_by("-created_at")
        .first()
    )
    if latest is not None:
        raise KeyClockBehind(latest.created_at)


def save_credential(
    request,
    service,
    configuration,
    actor,
    *,
    target,
    intent,
    value,
    record,
    settings,
):
    """Seal ``value`` and queue its selection together with ``settings``.

    ``intent`` is the page's verified signed intent: it fixes the request and
    staging identities, so a browser retry returns the original receipts. The
    key is checked against ``settings``, the settings the Administrator is
    saving, which the selection request then applies with the fingerprint.
    If the selection cannot be recorded once the key is staged, the key is
    cancelled rather than left to install without anything selecting it
    (#3795).

    ``record`` is None when adding Slack after setup: the selection request
    then adds the integration record together with its first key. Removing
    Slack leaves its last key file installed, so setting it up again replaces
    that file: the new request names it as the predecessor.

    A Workspace or Slack key is first admitted under the deployment profile
    (``admit_candidate``, #476): LOCAL takes only the mail-catcher document
    and every other profile refuses it; a Slack token is parsed the same way
    in every profile (#1399).

    ``request`` is the page's request or an ``AdminCaller``. A key
    replacement is a policy change: an automation caller records the
    ``policy_change`` notice and incident in the selection request's own
    durable transaction (``record_policy_change``, #2779).
    """
    # Checked before the key is sealed, in its own transaction: an automation
    # caller needs a live full-scope session. It records nothing
    # (``record=False``): the checks under the intake and request locks below
    # record the automation event with the action. A web caller of any
    # sign-in age passes (#1547).
    with transaction.atomic():
        sign_in_instant(request, record=False)
    if target in {"google_workspace", "slack"}:
        from parishkit.stewardship.deployment import (
            recorded_mail_redirect,
            recorded_profile,
        )

        try:
            admit_candidate(
                target, value, recorded_profile(), redirect=recorded_mail_redirect()
            )
        except ConfigError:
            raise ValueError("The credential has an invalid format.") from None
    # An early, clear refusal when the settings changed since the page's own
    # check a moment ago, before anything is sealed. It protects nothing by
    # itself: the comparison after the staging does (#3795).
    _current_base(service, intent)
    refuse_clock_set_back(target)
    records = integration_records(configuration.active_configuration.canonical_document)
    identifier = UUID(intent["request"])
    adding = record is None
    if adding:
        if target not in OPTIONAL_INTEGRATIONS:
            raise LookupError("Integration is unavailable.")
        # Setting up again reuses the removed integration's record identity,
        # which history keeps stable; otherwise a retry of the same save
        # derives the same new one.
        from .request_admission import historical_record_id

        record = {
            "id": historical_record_id(configuration.active_configuration.pk, target)
            or str(uuid5(SELECTION_NAMESPACE, f"record:{identifier}")),
            "values": {"kind": target, "settings": {}, "credential_fingerprint": None},
        }
        predecessor = leftover_key(target)
    else:
        predecessor = record["values"]["credential_fingerprint"]
    proposed = {**record, "values": {**record["values"], "settings": settings}}
    scope = authentication_scope(
        target,
        records | {target: proposed},
        recipient=configuration.testing_recipient,
    )
    from .handoff_discovery import public_handoff

    sealed = public_handoff(target).seal(identifier, value)
    fingerprint = credential_receipt(value, target)
    sealed_secret_request(
        request,
        configuration_digest=intent["base"],
        request_id=identifier,
        target=target,
        staging_reference=UUID(intent["staging"]),
        staging_lifetime=STAGING_LIFETIME,
        expected_fingerprint=predecessor,
        correlation_id=current_correlation(),
        sealed_candidate=sealed,
        candidate_fingerprint=fingerprint,
        required_consumers=tuple(
            role.value for role, names in ALLOWED_SECRETS.items() if target in names
        ),
        provider_settings=scope,
        service=service,
    )
    values = {"credential_fingerprint": fingerprint}
    if adding:
        values |= {"kind": target, "settings": settings}
    elif settings != record["values"]["settings"]:
        values["settings"] = settings

    def admit():
        """Repeat authorization and the base under the work lock.

        An automation caller's session is checked again here too
        (``sign_in_instant``), which locks its automation session row until
        this transaction commits, so a revocation committed after the intake
        is seen, and one racing it waits.
        """
        with work_transaction():
            current = authenticated_admin(request, store=service.store, read_only=True)
            if not allows(current, Capability.CONFIGURE) or (
                current.identity != actor.identity
            ):
                return False
            sign_in_instant(request)
            return True

    def attach(created):
        """An automation session's policy notice, with the selection request."""
        record_policy_change(request, actor.identity)

    # Once the staging has returned, every refusal must cancel the key, so
    # nothing may come before this ``try``. The file is compared again because
    # another change's can be selected just after the intake's own check. A
    # browser retry that is refused here cancels the first post's key too, if
    # its check has not begun: that save was made from the replaced settings,
    # so it would normally be refused as well.
    try:
        base = _current_base(service, intent)
        record_request(
            base_digest=intent["base"],
            patch=[
                {
                    "operation": "add" if adding else "update",
                    "section": "integrations",
                    "id": record["id"],
                    "values": values,
                }
            ],
            actor_id=actor.identity,
            request_key=selection_key(identifier),
            correlation_id=current_correlation(),
            admit=admit,
            request_schema=credential_request_schema(base.document()),
            attach=attach,
        )
    except Exception:
        cancel_secret_request(
            request_id=identifier,
            actor_id=actor.identity,
            correlation_id=current_correlation(),
        )
        raise
    return identifier
