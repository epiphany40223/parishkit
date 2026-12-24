"""Bind replacement fingerprints to target-owned, consumer-acknowledged evidence.

These are installation receipts, not delivery-readiness proofs. Bootstrap and
adding/removing an integration remain their separate owning workflows; ordinary
replacement of an existing reference must not nominate arbitrary fingerprints.
"""

import logging
from datetime import timedelta
from uuid import UUID, uuid5

from django.utils import timezone

from parishkit.config import ConfigError
from parishkit.stewardship.observability import Event, FailureKind, emit
from parishkit.stewardship.service_boundaries import ALLOWED_SECRETS

from .configuration_errors import ConfigurationReadinessUnavailable
from .configuration_models import AppliedConfigurationVersion
from .provider_context import validated_context
from .provider_models import ProviderValidationContext
from .secret_models import (
    SECRET_PENDING,
    CredentialConsumerAcknowledgement,
    SecretReplacementRequest,
)

TARGETS = frozenset({"parishsoft", "google_workspace", "slack"})
# Derives the selection request's key from the secret request's identity, so
# the status line and the installer can match the two, and an identical
# browser retry reuses both.
SELECTION_NAMESPACE = UUID("6f0f6c55-3e0b-4c43-9a71-5d2b1c6e7a10")
# Integration settings a key is never checked against: refresh timing is
# scheduling and the From name is presentation. Everything else in an
# integration's settings is its key scope (see authentication_scope).
NOT_KEY_SCOPE = frozenset(
    {
        "nightly_time",
        "full_refresh",
        "full_refresh_times",
        "delta_refresh",
        "quick_refresh_times",
        "refresh_rules",
        "refresh_schedule_mode",
        "sender_name",
    }
)


class OrganizationLocked(ConfigError):
    """The ParishSoft organization cannot change once its data is loaded."""


def loaded_organization():
    """The ParishSoft organization ID of the loaded data, or None before a load."""
    from parishkit.stewardship.source.snapshot_models import SourceCurrent

    return SourceCurrent.objects.values_list("organization_id", flat=True).first()


def refuse_organization_change(before, after):
    """Refuse a new ParishSoft organization ID once any data has been loaded.

    ``before`` and ``after`` are integration records by kind. Every refresh
    must read the organization whose data is loaded (``source.requests``),
    so a changed ID would stop them all. The settings form refuses it too;
    this check covers every path that records or installs a change.
    """
    if "parishsoft" not in before or "parishsoft" not in after:
        return
    old, new = (
        records["parishsoft"]["values"]["settings"].get("organization_id")
        for records in (before, after)
    )
    if old == new:
        return
    loaded = loaded_organization()
    if loaded is not None and str(loaded) != new:
        raise OrganizationLocked(
            "The ParishSoft organization cannot change after data is loaded."
        )


class StaleCredentialReceipt(ConfigError):
    """A retained receipt no longer describes current authentication inputs."""


def integration_records(document):
    """Copy the validated public records without consulting credential storage."""
    return {
        row["values"]["kind"]: row
        for row in document["sections"].get("integrations", [])
    }


def authentication_scope(target, records, *, recipient=None):
    """Match authentication inputs without treating an old recipient as readiness."""
    selected = dict(records[target]["values"]["settings"])
    if target == "parishsoft":
        organization = selected.get("organization_id")
        if (
            not isinstance(organization, str)
            or not organization.isascii()
            or not organization.isdecimal()
        ):
            raise ConfigError("Integration authentication scope is unavailable.")
        selected["organization_id"] = int(organization)
        if str(selected["organization_id"]) != organization:
            raise ConfigError("A canonical organization ID is required.")
    for name in NOT_KEY_SCOPE:
        selected.pop(name, None)
    if target == "google_workspace":
        email = records.get("email")
        if email is None:
            raise ConfigError("Outgoing email settings are unavailable.")
        selected.update(email["values"]["settings"])
        # The From name is presentation only, never credential scope.
        selected.pop("sender_name", None)
        selected["recipient"] = recipient
    return validated_context(target, selected)


def current_receipt(target, fingerprint, records):
    """Require the latest completed target replacement and every consumer ACK."""
    if target not in TARGETS or target not in records or fingerprint is None:
        raise ConfigError("An acknowledged integration credential is required.")
    if SecretReplacementRequest.objects.filter(
        target=target, state__in=SECRET_PENDING
    ).exists():
        raise ConfigurationReadinessUnavailable(
            "A credential replacement is still in progress."
        )
    receipt = (
        SecretReplacementRequest.objects.filter(target=target, state="applied")
        .order_by("-created_at", "-pk")
        .first()
    )
    required = sorted(
        role.value for role, names in ALLOWED_SECRETS.items() if target in names
    )
    if (
        receipt is None
        or receipt.resulting_fingerprint != fingerprint
        or sorted(receipt.required_consumers) != required
    ):
        raise StaleCredentialReceipt("The selected credential receipt is not current.")
    acknowledgements = dict(
        CredentialConsumerAcknowledgement.objects.filter(request=receipt).values_list(
            "consumer", "fingerprint"
        )
    )
    if acknowledgements != {consumer: fingerprint for consumer in required}:
        raise ConfigError("Credential consumer acknowledgements are incomplete.")
    context = ProviderValidationContext.objects.filter(
        request=receipt, target=target
    ).first()
    if context is None or context.settings != authentication_scope(
        target, records, recipient=context.settings.get("recipient")
    ):
        raise StaleCredentialReceipt(
            "The credential was checked against different settings."
        )
    return receipt


def selection_key(request_id):
    """The selection request's key is a pure function of the secret request."""
    return uuid5(SELECTION_NAMESPACE, str(request_id))


def _selected_kinds(request, records):
    """The integrations whose key ``request``'s patch selects, changed or not.

    A null fingerprint selects none: Slack may be added back without a key.
    """
    if request is None:
        return set()
    selected = {
        item["id"]
        for item in request.patch
        if item["section"] == "integrations"
        and item.get("values", {}).get("credential_fingerprint") is not None
    }
    return {kind for kind, row in records.items() if row["id"] in selected}


def _own_replacement(target, request):
    """The key change ``request`` was saved with, or None.

    A save records its key change and its selection request together, under
    matching identities (``selection_key``). A later **Finish switching**
    request has none of its own.
    """
    if request is None:
        return None
    return next(
        (
            identifier
            for identifier in SecretReplacementRequest.objects.filter(
                target=target, requested_by_id=request.actor_id
            ).values_list("pk", flat=True)
            if selection_key(identifier) == request.request_key
        ),
        None,
    )


def validate_installation(document, *, request=None):
    """Recheck selected key references before preparing/selecting any YAML files.

    ``request`` is the configuration request being installed. A key it
    selects needs a current receipt even when its fingerprint is the one
    already in use: the same key pasted again with a new mailbox or channel
    is checked against those settings, and must not apply them before that
    check passes (#3794). The receipt must also be the request's own key
    change's. With an unchanged fingerprint an earlier receipt, for the same
    key and the same settings, could otherwise admit a key change that the
    provider has just refused.
    """
    if document["predecessor_digest"] is None:
        return
    previous = AppliedConfigurationVersion.objects.get(
        digest=document["predecessor_digest"]
    )
    before = integration_records(previous.canonical_document)
    after = integration_records(document)
    refuse_organization_change(before, after)
    # Initial setup adds its integrations under the setup readiness owner. After
    # setup (the predecessor already has ParishSoft), an integration added with
    # its first key, such as Slack, needs a current receipt. Its predecessor is
    # whatever key file an earlier removal left installed, not a setting.
    # The keys setup selects belong to that owner too, so none is looked up.
    configured = "parishsoft" in before
    added = after.keys() - before.keys() if configured else set()
    selected = _selected_kinds(request, after) if configured else set()
    for target in TARGETS & ((before.keys() & after.keys()) | added):
        old = (
            before[target]["values"]["credential_fingerprint"]
            if target in before
            else None
        )
        proposed = after[target]["values"]["credential_fingerprint"]
        if old != proposed or target in selected:
            receipt = current_receipt(target, proposed, after)
            own = _own_replacement(target, request)
            if own is not None and own != receipt.pk:
                raise StaleCredentialReceipt("This request's own key was not accepted.")
            if target in before and receipt.expected_fingerprint != old:
                raise ConfigError("Credential replacement has a different predecessor.")


# A key installed but not selected for this long is logged as an error by the
# consumer that holds for it: the automatic switch takes about a minute, so
# this is stuck, and held mail must not wait unnoticed (#338 review). The
# log repeats at most hourly per key in each process.
SWITCH_ALERT_AFTER = timedelta(minutes=15)
SWITCH_ALERT_EVERY = timedelta(hours=1)
# The last alert per key change, in this process. It holds one entry: only
# the latest change of a target can be stuck at a time.
_alerted = {}


def switching(target, fingerprint):
    """True while ``target``'s key is changing to the installed ``fingerprint``.

    From the moment a credential installer renames a new key into place until
    a configuration request selects its fingerprint, a consumer that compares
    the file with the applied configuration sees a mismatch. That is not a
    bad key: the change is still in progress, or it is installed and waits
    for an Administrator to select **Finish switching to the new key** (for
    example after its automatic selection failed). Consumers hold their work
    and retry later instead of spending their attempts on it (#307 M1).
    Any other mismatch is still a refusal.

    A key that stays installed but unselected past ``SWITCH_ALERT_AFTER`` is
    also logged as an ERROR, so held work is noticed even when nobody opens
    the integration's page; the Admin home page shows it too.
    """
    latest = (
        SecretReplacementRequest.objects.filter(target=target)
        .order_by("-created_at", "-pk")
        .values_list("pk", "state", "resulting_fingerprint", "updated_at")
        .first()
    )
    if latest is None:
        return False
    identifier, state, installed, changed_at = latest
    if state in SECRET_PENDING:
        return True
    if state != "applied" or installed != fingerprint:
        return False
    _alert_unfinished(identifier, changed_at)
    return True


def _alert_unfinished(identifier, installed_at):
    """Log a long-unfinished key switch as an ERROR, at most hourly per key."""
    now = timezone.now()
    if now - installed_at < SWITCH_ALERT_AFTER:
        return
    last = _alerted.get(identifier)
    if last is not None and now - last < SWITCH_ALERT_EVERY:
        return
    _alerted.clear()
    _alerted[identifier] = now
    emit(
        Event.INSTALLER_REQUEST_FAILED,
        level=logging.ERROR,
        failure_kind=FailureKind.CREDENTIAL_SWITCH_UNFINISHED,
    )
