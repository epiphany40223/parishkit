"""Original-login cancellation remains available across setup's YAML select gap.

This is the sole read-only exception to ordinary configuration coherence. The
still-applied bootstrap policy authenticates only cancellation of its exact
bound setup successor. It never admits editing, another session, a new attempt,
an applied successor, or an arbitrary mismatched manifest.
"""

from dataclasses import dataclass
from uuid import UUID

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.web.refusals import UserFacingMissing

from .admin_session_store import stored_key
from .bootstrap_schema import BOOTSTRAP_SCHEMAS
from .models import PortalSession
from .policy import Capability, allows
from .runtime_models import ConfigurationActivation, SystemConfiguration
from .sessions import authenticated_admin, database_now
from .setup_models import SetupAttempt, SetupConfigurationIntent
from .setup_policy import ExpiryReason, SetupState
from .setup_staging import _expire, _expiry, _status, cancel_setup


@dataclass(frozen=True)
class _CancellationAuthority:
    """Use applied bootstrap policy only while both real identities stay exact.

    This object never leaves this module or enters the shared auth runtime. Each
    read rechecks actual authority; the enclosing work lock prevents concurrent
    activation, and a manifest change cannot silently expand the exception.
    """

    store: object
    base: object
    candidate_id: UUID
    candidate_digest: str

    def _verify(self):
        """The installer may select only this exact base or bound successor."""
        selected = self.store.active()
        if selected is None or (selected.version_id, selected.digest) not in {
            (self.base.version_id, self.base.digest),
            (self.candidate_id, self.candidate_digest),
        }:
            raise ConfigError(
                "Setup cancellation has unrelated configuration authority."
            )

    def active(self):
        """Return only the verified still-applied predecessor's complete policy."""
        self._verify()
        return self.base

    def manifest_reference(self):
        """Perform the second real manifest check required by policy admission."""
        self._verify()
        return self.base.version_id, self.base.digest


def _owned(request, service, attempt_id=None, *, activity=False):
    """Resolve original session binding before considering predecessor authority.

    ``activity`` records the request as the Administrator's activity, as a
    form does (Load again, #2506); reads and Cancel setup leave it false.
    """
    if service.configured():
        raise PermissionError("Completed setup cannot be cancelled.")
    session = PortalSession.objects.filter(
        session_id=stored_key(request.session)
    ).first()
    if session is None:
        raise PermissionError("Setup cancellation requires its original login.")
    rows = SetupConfigurationIntent.objects.select_related(
        "request__base", "attempt"
    ).filter(attempt__session_id=session.pk, attempt__owner_id=session.principal_id)
    if attempt_id is not None:
        rows = rows.filter(attempt_id=attempt_id)
    intent = rows.first()
    if intent is None:
        # Read from another browser, after signing in again in the same one,
        # or before this sign-in's own setup is finishing, so the advice must
        # hold for all three. It says nothing about an attempt.
        raise UserFacingMissing(
            _("This sign-in has no setup that is finishing."),
            fix=_(
                "Only the sign-in that started a setup can watch or cancel it "
                "while it finishes. If that was another browser, go back to it. "
                "If you have signed in again since, open the setup overview to "
                "see where setup stands."
            ),
            link=reverse("admin:setup"),
            link_label=_("Open the setup overview"),
        )
    runtime = SystemConfiguration.objects.get()
    if (
        runtime.mode != "testing"
        or runtime.restore_review_required
        or runtime.current_campaign_id is not None
        or runtime.active_configuration_id != intent.attempt.base_id
        or intent.request.base_id != intent.attempt.base_id
        or intent.request.base.validation_schema not in BOOTSTRAP_SCHEMAS
        or intent.attempt.state not in {SetupState.FROZEN, SetupState.EXPIRED}
        or ConfigurationActivation.objects.filter(request=intent.request).exists()
    ):
        raise PermissionError("Setup finalization cannot be cancelled.")
    authority = _CancellationAuthority(
        service.store,
        service.store.read_version(intent.request.base_id),
        intent.request.candidate_version_id,
        intent.request.candidate_digest,
    )
    actor = authenticated_admin(request, store=authority, activity=activity)
    if (
        not allows(actor, Capability.CONFIGURE)
        or actor.identity != intent.attempt.owner_id
        or request.portal_session.pk != intent.attempt.session_id
    ):
        raise PermissionError("Setup cancellation requires its original Administrator.")
    return actor, intent.attempt


def cancellation_status(request, service):
    """Return only safe attempt metadata; a GET cannot cancel or renew activity."""
    with work_transaction():
        _, attempt = _owned(request, service)
        return _status(attempt)


def cancel_finalizing_setup(request, service, attempt_id):
    """Fence the exact attempt; only the installer may journal and restore files."""
    if not isinstance(attempt_id, UUID):
        raise TypeError("An exact setup attempt UUID is required.")
    with work_transaction():
        actor, attempt = _owned(request, service, attempt_id)
        # Expiry scrubs public drafts in this same transaction. Prepared source,
        # secret and file cleanup remains with its distinct fenced owner.
        reason = _expiry(attempt, database_now()) or ExpiryReason.CANCELLED
        return _status(_expire(attempt, actor_id=actor.identity, reason=reason))


def cancel_for_sign_out(request, service, attempt_id):
    """Cancel the signed-in Administrator's own attempt as Sign out asks (#2272).

    The same cancellation as Cancel setup, run synchronously (reason
    ``cancelled``) before the session is revoked. A collecting or loading
    attempt uses the wizard's cancel; a finishing (frozen) one uses the
    original-login cancel, which works across the YAML selection gap. Both
    re-check that this exact attempt belongs to this very session and owner,
    so a posted id of someone else's attempt is refused. Returns ``"collecting"``
    or ``"finishing"`` for the sign-in page's notice, or None when this session
    owns no live attempt with that id (nothing is cancelled).
    """
    # The logout view has not authenticated yet, so find this browser's own
    # session row as _owned does; the cancellation then authenticates and
    # compares the attempt's session and owner again.
    session = PortalSession.objects.filter(
        session_id=stored_key(request.session)
    ).first()
    if session is None:
        return None
    state = (
        SetupAttempt.objects.filter(pk=attempt_id, session_id=session.pk)
        .values_list("state", flat=True)
        .first()
    )
    if state == SetupState.FROZEN:
        cancel_finalizing_setup(request, service, attempt_id)
        return "finishing"
    if state in {SetupState.COLLECTING, SetupState.LOADING}:
        cancel_setup(request, service, attempt_id)
        return "collecting"
    return None
