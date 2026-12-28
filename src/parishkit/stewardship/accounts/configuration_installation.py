"""Internal PostgreSQL materializer and resumable configuration/policy installer.

No service, route, or command exposes this implementation. Actor UUIDs are
attribution, not authorization, with one exception: a login-policy change
confirmed by a portal user is applied only while that user is still an
Administrator, rechecked here under the installation lock and again inside the
activation transaction with the identity row share-locked. Online Admin
admission, credential evidence, offline bootstrap/recovery interlocks, and
service grants/mounts remain required before exposure. Versioned policy is
supported internally; operational secret, campaign and mode changes are not.
Request IDs are references, never credentials.
"""

import re
from contextlib import contextmanager
from time import monotonic
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, connection, transaction

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.live_end_date import EndRefusal
from parishkit.stewardship.campaigns.work_locks import (
    lock_current_campaign_exports,
    refuse_lost_transaction,
)
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.storage import StorageInvariantError

from .authority import apply_version, authority_mismatch, recover_active
from .configuration_errors import (
    ConfigurationHistoryInvalid,
    ConfigurationReadinessUnavailable,
)
from .configuration_requests import _identities, _status
from .configuration_snapshots import is_prepared, prepare_snapshot
from .installation_lock import installation_lock, work_order_held
from .request_admission import intake_base
from .request_models import ConfigurationChangeRequest, ConfigurationRequestCheckpoint
from .request_patch import MANUAL_POLICY_REQUEST_SCHEMAS, build_candidate
from .runtime_models import ConfigurationActivation, SystemConfiguration
from .setup_configuration import REQUEST_SCHEMAS as SETUP_REQUEST_SCHEMAS

# Request authorities that only an offline operator command installs.
OFFLINE_AUTHORITIES = frozenset({"operator_recovery", "operator_upgrade"})

# How long the database must refuse a change that passed every check, try after
# try, before the change is failed: until then it holds up every later one
# (#4091). A failed pass is tried again within about a minute, so a longer gap
# is an outage, which says nothing about the change.
REFUSED_SECONDS = 15 * 60
REFUSED_GAP_SECONDS = 3 * 60
# The request refused by this process's latest passes, with the first and the
# last refusal's time. Any other outcome of a pass, such as waiting for an
# email, removes it; so does a restart, which only makes it wait longer.
_refused = {}


class DatabaseMaterializer:
    """Match the existing file protocol with atomic durable PostgreSQL effects.

    Bound to one immutable request, or to empty-deployment root preparation.
    Nested use of this same instance shares its lock, never a second SQL claim.
    """

    def __init__(
        self,
        store,
        *,
        actor_id,
        correlation_id,
        request=None,
        testing_recipient=None,
        deployment_id=None,
        admit_campaign=None,
    ):
        """Bind one request, or an initial recipient committed only at activation."""
        # The two offline operator authorities: Admin-access recovery and the
        # users upgrade (#952). Each is attributed to its named operator.
        if request is not None and request.authority in OFFLINE_AUTHORITIES:
            _identities(correlation_id)
            if actor_id is not None or request.actor_id is not None:
                raise ConfigError("Offline recovery cannot impersonate a portal actor.")
        else:
            _identities(actor_id, correlation_id)
        self.store, self.actor_id, self.correlation_id = store, actor_id, correlation_id
        self.request = request
        self.testing_recipient = testing_recipient
        if deployment_id is not None and not isinstance(deployment_id, UUID):
            raise ConfigError("An explicit deployment UUID is required.")
        self.deployment_id = deployment_id
        self.admit_campaign = admit_campaign
        # A login-policy request's activation-time actor recheck, run inside
        # the activation transaction with the identity row share-locked.
        self.admit_actor = None
        self._guard = None
        # The digest whose whole history was verified under the lock held now.
        self._proven = None

    @contextmanager
    def lock(self):
        """Pin one connection throughout file writes and separate durable commits."""
        if self._guard is not None:
            self._guard.check()
            yield
            return
        with installation_lock() as guard:
            self._guard, self._proven = guard, None
            try:
                yield
            finally:
                self._guard = self._proven = None

    def _check(self):
        """Reject uncoordinated calls and connections lost between durable steps."""
        if self._guard is None:
            raise StorageInvariantError("Configuration installation requires its lock.")
        self._guard.check()

    def active_digest(self):
        """Return runtime's protected pointer, never the newest prepared snapshot."""
        self._check()
        digest = SystemConfiguration.objects.values_list(
            "active_configuration__digest", flat=True
        ).first()
        self._check()
        return digest

    def is_prepared(self, digest):
        """Verify the full immutable canonical/projection history before activation."""
        self._check()
        prepared = is_prepared(digest)
        self._check()
        self._proven = digest if prepared else None
        return prepared

    def checkpoint(self, state, *, failure_code=""):
        """Append a durable state with atomic safe audit; exact repeats do nothing."""
        self._check()
        if self.request is None:
            return
        with transaction.atomic(durable=True):
            self._record(state, failure_code)

    def _record(self, state, failure_code):
        """Append the checkpoint inside the caller's transaction, request row locked."""
        request = ConfigurationChangeRequest.objects.select_for_update().get(
            pk=self.request.pk
        )
        current = _status(request)
        if current.state == state:
            return
        ConfigurationRequestCheckpoint.objects.create(
            request=request,
            sequence=current.sequence + 1,
            state=state,
            failure_code=failure_code,
            actor_id=self.actor_id,
            correlation_id=self.correlation_id,
        )

    def _candidate(self, version):
        """No requestless successor or mismatched request can select a manifest."""
        if self.request is None:
            if version.predecessor_digest is not None:
                raise ConfigError("Only the initial configuration may omit a request.")
        elif (
            version.version_id != self.request.candidate_version_id
            or version.digest != self.request.candidate_digest
            or self.actor_id != self.request.actor_id
        ):
            raise ConfigError("Configuration candidate does not match its request.")

    def prepare(self, version):
        """Commit the snapshot before its checkpoint; retry an intervening crash."""
        self._check()
        self._candidate(version)
        self._admit(version)
        prepare_snapshot(
            version, actor_id=self.actor_id, correlation_id=self.correlation_id
        )
        # A release before #4091 may have left the request a state further on.
        if self.request is None or _status(self.request).state != "yaml_activated":
            self.checkpoint("prepared")

    def _admit(self, version):
        """Refuse a candidate that the site's present state does not allow."""
        from .branding_validation import validate_installation as validate_branding
        from .integration_selection import validate_installation as validate_credentials

        validate_branding(version.document(), actor_id=self.actor_id)
        validate_credentials(version.document(), request=self.request)
        from parishkit.stewardship.campaigns.admission import validate_installation

        validate_installation(
            version.document(), request_id=self.request.pk if self.request else None
        )
        self._campaign_admission()

    @contextmanager
    def switch(self, version, *, selected=False):
        """Check once more, then keep the work order until activation has ended.

        ``prepare`` checked without a lock, so a batch of emails may have
        begun since; the database would refuse to replace its schedule with
        the YAML already switched, and every page would answer 503 (#4091).
        Under the work order nothing can begin between this check and the
        activation. A change that must wait raises here, its YAML not selected.

        The second defence: whatever else makes the activation fail, the base
        is selected again, and the request stays ``prepared`` for a later pass.
        A refusal recorded as final is restored by ``_restore_refused``.
        """
        self._check()
        with work_order_held():
            if not selected:
                # First, since the admission below would only have it wait: a
                # live end edit that can no longer apply (#944) is journaled
                # and failed now, with the base still selected, rather than
                # switched to and refused at activation.
                refusal = self._end_refusal(version.document())
                if refusal is not None:
                    with transaction.atomic(durable=True):
                        self._journal_end(refusal)
                    self._refuse_end(refusal)
                self._admit(version)
            try:
                yield
            except ActivationRefused:
                raise
            except Exception:
                self._select_base(version)
                raise

    def _select_base(self, version):
        """Select the base again after ``version``'s activation failed.

        Only while the database is seen to be on the base still. A lost
        connection can't tell: the YAML then stays, and the next pass finishes
        or undoes the change. A failure here is logged, since the activation's
        own error is the one to raise.
        """
        if self.request is None:
            return
        try:
            self._check()
        except StorageInvariantError:
            return  # The connection is lost, which the raised error says.
        try:
            reference = self.store.manifest_reference()
            if (
                reference == (version.version_id, version.digest)
                and self.active_digest() == version.predecessor_digest
            ):
                self.store.select(self.store.read_version(self.request.base_id))
        except Exception as error:
            emit_failure(error, event=Event.INSTALLER_REQUEST_FAILED)

    def activate(self, digest):
        """Require exact selected YAML, then commit pointer/request/audit together.

        A history proven since this session took the installer lock is not read
        again: its rows can't change, and the work order is held here (#4091).
        """
        self._check()
        selected = self.store.active()
        if (
            selected is None
            or selected.digest != digest
            or (self._proven != digest and not self.is_prepared(digest))
        ):
            raise ConfigError("Activation requires exact prepared YAML authority.")
        self._candidate(selected)
        current = self.active_digest()
        if current == digest:
            return
        if selected.predecessor_digest != current:
            raise ConfigError(
                "Activation cannot skip or roll back configuration history."
            )
        try:
            refused = self._activation(selected)
        except Exception as error:
            if self.request is None or self.request.authority != "operator_upgrade":
                raise
            refused = self._upgrade_aborted(error)
        if isinstance(refused, EndRefusal):
            self._refuse_end(refused)
        if refused:
            raise refused

    def _upgrade_aborted(self, error):
        """Fail the users upgrade whose activation aborted unrefused (#952).

        A refusal SQL raises is recorded inside the activation itself
        (``_apply_upgrade``). Any other abort (a deadlock, a statement
        timeout, a raise that is not 23514) rolls the activation back with
        the manifest already naming the candidate; retrying would only fail
        the same way, and until the manifest is restored nothing is
        coherent, offline Admin-access recovery included. The upgrade runs
        offline, so nothing else competes with it and such an abort is
        treated as final: the failure is recorded and the caller selects
        the base manifest again, as for any refused activation. A lost
        connection has lost the installation lock too and cannot record
        anything; that state stays for ``upgrade-users`` to resume or for
        ``recover-admin`` to undo (``abandon_interrupted_upgrade``).
        """
        emit_failure(error, event=Event.INSTALLER_REQUEST_FAILED)
        self._check()
        self.checkpoint("failed", failure_code="invalid_candidate")
        return UpgradeRefused(
            "The users upgrade failed at activation; "
            "the previous configuration is selected again."
        )

    def _activation(self, selected):
        """Run the one activation transaction; return its recorded refusal, if any."""
        refused = False
        with transaction.atomic(durable=True):
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [736220, 1])
            # An end-date edit or reopen is a campaign transition: order it
            # with that campaign's export admission before any row lock.
            lock_current_campaign_exports()
            runtime = SystemConfiguration.objects.select_for_update().first()
            # A live end edit's guards, judged under the locks the activation
            # trigger takes (#944). A refusal is journaled in this
            # transaction and restored below, never left selected.
            end_refusal = self._end_refusal(selected.document())
            if end_refusal is None:
                self._campaign_admission()
            from parishkit.stewardship.campaigns.live_ministries import (
                live_selection_admitted,
            )

            from .chair_seeding import confirmable

            if end_refusal is not None:
                self._journal_end(end_refusal)
                refused = end_refusal
            elif self.admit_actor is not None and not self.admit_actor():
                # The refusal is committed under the very lock that judged it,
                # so no crash before the YAML restore can let a later pass, the
                # actor authorized again by then, judge the request afresh.
                self._record("failed", "actor_unauthorized")
                refused = ActorUnauthorized(
                    "The confirming Administrator is no longer one."
                )
            elif not confirmable(
                self.request, selected.version_id, selected.document()
            ):
                # A confirmed Chairperson the promoted source no longer shows:
                # judged under the lock source promotion takes too, recorded
                # durably, and restored like any other refusal.
                self._record("failed", "invalid_candidate")
                refused = SeedUnconfirmable("The confirmed Chairperson is no longer.")
            elif not live_selection_admitted(
                selected.document(),
                runtime.current_campaign_id if runtime is not None else None,
            ):
                # A promotion between preflight and here dropped a Ministry
                # being added to the live campaign: refused under the lock
                # promotion takes, recorded, and restored like the others.
                self._record("failed", "invalid_candidate")
                refused = LiveMinistryUnavailable(
                    "An added Ministry is no longer current and active."
                )
            else:
                refused = self._apply_or_refuse(runtime, selected)
            # Its last step, the leader comparison, catches its own errors.
            refuse_lost_transaction()
        return refused

    def _apply_or_refuse(self, runtime, selected):
        """Apply inside the activation; return a live end edit's refusal, if any.

        Only the clock can change between the end-edit checks above and the
        activation trigger, which refuses an end that passed meanwhile. For a
        request with a bound end edit, that refusal (any integrity refusal,
        so none can leave the candidate selected) rolls back to a savepoint
        and is journaled instead, so the request ends failed and its base is
        restored (#944). Every other request's refusal propagates as before.
        """
        from parishkit.stewardship.campaigns.live_end_date import end_intent, refusal

        if self.request is not None and self.request.authority == "operator_upgrade":
            return self._apply_upgrade(runtime, selected)
        if self.request is None or end_intent(self.request.pk) is None:
            self._apply(runtime, selected)
            return None
        try:
            with transaction.atomic():
                self._apply(runtime, selected)
        except IntegrityError as error:
            emit_failure(error, event=Event.INSTALLER_REQUEST_FAILED)
            reason = self._end_refusal(selected.document()) or refusal("refused")
            self._journal_end(reason)
            return reason
        return None

    def _apply_upgrade(self, runtime, selected):
        """Apply the users upgrade (#952), or record SQL's refusal of it.

        SQL's users-form guard repeats Python's check that every
        Administrator is kept, and refuses at activation if the two ever
        disagree. The YAML manifest already names the candidate by then, so
        an unrecorded refusal would leave the manifest ahead of the database
        for good: every coherence check, and so offline Admin-access recovery
        itself, would refuse until a backup restore. Instead the refusal
        rolls back to a savepoint and is recorded as this request's failure
        in the same transaction, and the installer selects the base manifest
        again (``_restore_refused``), as for any other refused activation.
        """
        try:
            with transaction.atomic():
                self._apply(runtime, selected)
        except IntegrityError as error:
            emit_failure(error, event=Event.INSTALLER_REQUEST_FAILED)
            self._record("failed", "invalid_candidate")
            return UpgradeRefused("The users upgrade was refused at activation.")
        return None

    def _end_refusal(self, document):
        """Why this request's live end edit can no longer apply, or None (#944)."""
        if self.request is None:
            return None
        from parishkit.stewardship.campaigns.live_end_date import end_edit_refusal

        return end_edit_refusal(self.request.pk, document)

    def _journal_end(self, refusal):
        """Journal a live end edit's refusal in the caller's transaction (#944).

        The abort is attributed to the request's own actor, whose change it
        refuses; its reason is the refusal's fixed sentence, which Change
        status shows in the page's words.
        """
        from parishkit.stewardship.campaigns.configuration_intents import (
            journal_abort,
        )
        from parishkit.stewardship.campaigns.live_end_date import end_intent

        journal_abort(
            end_intent(self.request.pk),
            reason=refusal.reason,
            actor_id=self.request.actor_id,
            correlation_id=self.correlation_id,
        )

    def _refuse_end(self, refusal):
        """Restore the base for a journaled end-edit refusal, then raise it.

        The journal committed first, so a crash before or during the restore
        leaves the request resumable: the next installer pass recovers the
        abort (``recover_configuration_abort``) before anything else.
        """
        self.restore_aborted_candidate()
        raise EndEditRefused(refusal.reason)

    def _apply(self, runtime, selected):
        """Commit the pointer, request and audit effects inside the activation."""
        if runtime is None:
            if self.request is not None or self.testing_recipient is None:
                raise ConfigError("Runtime configuration is not initialized.")
            runtime = SystemConfiguration.objects.create(
                **({"id": self.deployment_id} if self.deployment_id else {}),
                testing_recipient=self.testing_recipient,
                actor_id=self.actor_id,
                correlation_id=self.correlation_id,
            )
        from parishkit.stewardship.campaigns.leader_changes import (
            leader_pointers,
            record_leader_changes,
        )

        # In this transaction, so that a refused activation leaves the request
        # ``prepared``, from which it can still be applied, or refused for good.
        if self.request is not None:
            self._record("yaml_activated", "")

        # The pointers Ministry leadership derives from, read before SQL
        # moves the configuration pointer, for the count-only audit below
        # (#1034): leader roles and Ministries both change Ministry
        # leaders' scope without a ParishSoft refresh.
        leaders = leader_pointers()
        activation = ConfigurationActivation.objects.create(
            configuration_id=selected.version_id,
            predecessor_id=runtime.active_configuration_id,
            sequence=runtime.configuration_sequence,
            request=self.request,
            actor_id=self.actor_id,
            correlation_id=self.correlation_id,
        )
        from .chair_seeding import record_seed_evidence

        # A Chairperson-seeded request from before #922 still records its
        # retained identity; nothing reconciles seeds any more, since they
        # grant no scope.
        record_seed_evidence(activation, self.request)
        # SQL inserts Applied, safe audit, and the runtime pointer in this
        # same transaction. A failure in any effect rolls them all back.
        # The leader comparison is best-effort and never fails activation.
        record_leader_changes(
            leaders, subject_id=self.request.pk if self.request else None
        )

    def _campaign_admission(self):
        """Exceptional edits require fresh owning proof, even after YAML selection."""
        if self.request is None:
            return
        from parishkit.stewardship.campaigns.configuration_intents import verify_intent

        verify_intent(self.request.pk, self.admit_campaign)

    def restore_aborted_candidate(self):
        """Recover an exact durable abort, preserving every applied configuration.

        Abort attribution lives on its immutable decision; technical request
        checkpoints retain the original request actor even when another current
        Admin resolves it. The caller must recheck that Admin's authority first.
        """
        from parishkit.stewardship.campaigns.models import CampaignConfigurationAbort

        from .setup_models import SetupConfigurationAbort

        self._check()
        request = self.request
        journal = (
            SetupConfigurationAbort
            if request is not None and request.request_schema in SETUP_REQUEST_SCHEMAS
            else CampaignConfigurationAbort
        )
        if (
            request is None
            or not journal.objects.filter(intent__request=request).exists()
        ):
            raise StorageInvariantError(
                "Exceptional cancellation requires its journal."
            )
        status = _status(request)
        if status.state == "failed" and status.failure_code == "invalid_candidate":
            return status
        runtime = SystemConfiguration.objects.get()
        if ConfigurationActivation.objects.filter(request=request).exists():
            raise StorageInvariantError("Cannot cancel an applied configuration.")
        selected = self.store.active()
        if runtime.active_configuration_id != request.base_id:
            # The journal prevented this candidate from ever applying. Another
            # valid install may advance after the abort crash; finish only its
            # receipt, without rewinding that newer, coherent authority.
            if (
                selected is None
                or selected.version_id != runtime.active_configuration_id
            ):
                raise StorageInvariantError(
                    "Exceptional cancellation has unrelated YAML authority."
                )
            self.checkpoint("failed", failure_code="invalid_candidate")
            return _status(request)
        if selected is None or selected.version_id not in {
            request.base_id,
            request.candidate_version_id,
        }:
            raise StorageInvariantError(
                "Exceptional cancellation has unrelated YAML authority."
            )
        self._check()
        if selected.version_id != request.base_id:
            self.store.select(self.store.read_version(request.base_id))
        self._check()
        self.checkpoint("failed", failure_code="invalid_candidate")
        return _status(request)


def prepare_initial_configuration(
    store, version, *, testing_recipient, actor_id, correlation_id, deployment_id=None
):
    """Internal empty-runtime setup, not the operational bootstrap command.

    The recipient is database runtime state, not inserted into parish YAML.
    Matching interrupted initialization is retryable; a configured deployment
    cannot use this primitive to replace its recipient or initial authority.
    """
    if (
        type(testing_recipient) is not str
        or len(testing_recipient) > 254
        or re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", testing_recipient) is None
    ):
        raise ConfigError("A valid Testing recipient is required.")
    try:
        validate_email(testing_recipient)
    except ValidationError:
        raise ConfigError("A valid Testing recipient is required.") from None
    if version.predecessor_digest is not None:
        raise ConfigError("Initialization requires a root configuration.")
    materializer = DatabaseMaterializer(
        store,
        actor_id=actor_id,
        correlation_id=correlation_id,
        testing_recipient=testing_recipient,
        deployment_id=deployment_id,
    )
    with materializer.lock():
        runtime = SystemConfiguration.objects.first()
        if runtime is not None and (
            runtime.testing_recipient != testing_recipient
            or (deployment_id is not None and runtime.pk != deployment_id)
        ):
            raise ConfigError(
                "Existing runtime configuration does not match initialization."
            )
        selected = store.active()
        if selected is not None and selected.digest == version.digest:
            if runtime is None:
                # Offline pre-migration bootstrap may have selected the exact
                # root before application tables existed. Only this confirmed
                # empty-runtime path may prepare it before ordinary recovery.
                materializer.prepare(version)
            recover_active(store, materializer)
        apply_version(store, materializer, version)


def install_request(store, *, request_id, correlation_id, admit_campaign=None):
    """Resume an intent without claiming work that cannot yet be admitted.

    Operational preflight errors leave staged requests cancellable. A selected
    YAML whose activation was cut short is activated by the next pass, or, when
    the database refuses it, replaced by the base again (#4091), and the request
    waits. One that passes every check and is still refused by the database for
    REFUSED_SECONDS ends failed. No arbitrary exception text enters checkpoints
    or audit.
    """
    _identities(request_id, correlation_id)
    request = (
        ConfigurationChangeRequest.objects.select_related("base")
        .filter(pk=request_id)
        .first()
    )
    if request is None:
        raise LookupError("Configuration request is unavailable.")
    if request.authority != "admin":
        raise ConfigError("Operator recovery requires the offline workflow.")
    return _install_request(
        store,
        request=request,
        correlation_id=correlation_id,
        admit_campaign=admit_campaign,
    )


class ActivationRefused(Exception):
    """An activation refused under its own lock, recorded durably before raising.

    The manifest is already selected when the refusal is judged, so every
    refusal is followed by the same restore of the previous configuration.
    """


class ActorUnauthorized(ActivationRefused):
    """The Administrator who confirmed a login-policy change no longer is one."""


class SeedUnconfirmable(ActivationRefused):
    """A confirmed Chairperson the promoted source no longer shows as one."""


class LiveMinistryUnavailable(ActivationRefused):
    """A Ministry added to a live campaign is no longer current and active (#342)."""


class UpgradeRefused(ActivationRefused):
    """SQL refused the offline users upgrade at activation (#952)."""


class EndEditRefused(ActivationRefused):
    """A live end edit that could no longer apply, journaled and restored (#944)."""


def actor_authorized(request, *, lock):
    """Whether the confirming portal user still holds `manage_users` under the base.

    Evaluated against the policy being replaced, with the same evaluator a
    sign-in uses. With `lock`, inside the activation transaction, the identity
    row is read FOR SHARE, so a disable or an address refresh cannot commit
    between this read and the activation it protects; the configuration
    installer holds the one column-level UPDATE grant PostgreSQL requires for
    that share lock, the same way the runtime roles lock their own rows. The
    lock order stays the one every holder uses, work lock then runtime row then
    identity row, and an identity writer never waits on the work lock, so no
    cycle forms. An actor that is not a portal user, such as operator recovery
    or a system producer, is admitted by its own boundary and is not judged
    here; offline roles install such requests alone and need no such grant.
    """
    from .policy import Capability, Principal, allows, resolve_roles

    if request.actor_id is None:
        return True
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT email, hosted_domain, disabled FROM stewardship_portal_user "
            "WHERE id=%s" + (" FOR SHARE" if lock else ""),
            [request.actor_id],
        )
        row = cursor.fetchone()
    if row is None:
        return True
    email, hosted_domain, disabled = row
    if disabled:
        return False
    records = [
        record
        for record in request.base.canonical_document["sections"].get("login_rules", [])
        if record["values"].get("email") == email
        or record["values"].get("domain") == email.rsplit("@", 1)[1]
    ]
    # Managing users needs Administrator, which only a login rule grants, so
    # the role-derived Ministry scope (#922) cannot matter here.
    roles, ministries = resolve_roles(email, hosted_domain, records)
    return allows(
        Principal(request.actor_id, roles, ministries), Capability.MANAGE_USERS
    )


def _install_request(store, *, request, correlation_id, admit_campaign=None):
    """Shared checkpoint engine after its distinct online/offline authority boundary."""
    materializer = DatabaseMaterializer(
        store,
        actor_id=request.actor_id,
        correlation_id=correlation_id,
        request=request,
        admit_campaign=admit_campaign,
    )
    with materializer.lock():
        refusals = _refused.pop(request.pk, None)
        current = _status(request)
        # First, before the abort recoveries, which refuse a manifest naming
        # neither this request's base nor its candidate.
        _restore_refused(store, materializer._check)
        from .setup_installation import recover_setup_abort

        setup_abort = recover_setup_abort(materializer)
        if setup_abort is not None:
            return setup_abort
        from parishkit.stewardship.campaigns.configuration_intents import (
            recover_configuration_abort,
        )

        aborted = recover_configuration_abort(materializer)
        if aborted is not None:
            return aborted
        if current.state in {"cancelled", "failed", "applied"}:
            from parishkit.stewardship.campaigns.configuration_intents import (
                verify_intent_receipt,
            )

            verify_intent_receipt(request.pk, admit_campaign)
            return current
        if request.request_schema in SETUP_REQUEST_SCHEMAS:
            from .setup_preparation import prepare_setup_configuration

            return prepare_setup_configuration(materializer)
        # A login-policy change, including a Ministry assignment, confirmed by
        # a portal user is applied only while that Administrator is still one
        # under the policy being replaced. The activation transaction rechecks
        # it with the identity row share-locked, on the ordinary path and on
        # the recovery path alike, and commits the refusal itself, so no crash
        # around the YAML restore can let a later pass activate the request.
        policy_change = any(
            type(item) is dict and item.get("section") == "login_rules"
            for item in request.patch
        )
        if policy_change:
            materializer.admit_actor = lambda: actor_authorized(request, lock=True)
        selected = store.active()
        active_digest = materializer.active_digest()
        if active_digest is None:
            raise ConfigError("Runtime configuration is not initialized.")
        yaml_digest = selected.digest if selected else None
        if yaml_digest != active_digest:
            if yaml_digest != request.candidate_digest:
                raise ConfigError("Another configuration requires recovery first.")
            try:
                recover_active(store, materializer)
            except ActivationRefused:
                _restore_refused(store, materializer._check)
            return _status(request)

        failure_code = ""
        intent = None
        if active_digest != request.base.digest:
            failure_code = "stale_base"
        elif policy_change and not actor_authorized(request, lock=False):
            # A disabled identity or a rule revoked since confirmation leaves
            # the base digest unchanged, so the stale-base check alone would
            # still activate their grant. Refused here, before any file is
            # written; the recheck at activation catches a change that lands
            # between the two. Outside the candidate validation, so an error
            # judging the actor is never recorded as a malformed candidate.
            failure_code = "actor_unauthorized"
        elif (refusal := materializer._end_refusal(None)) is not None:
            # A live end edit that can no longer apply (#944): the campaign
            # changed, closed or began closing, or work holds it. Refused
            # before any file is written, so the queue moves on rather than
            # retrying it ahead of every later request. A candidate whose new
            # end has passed is the campaign validation's refusal below.
            failure_code = refusal.failure_code
        else:
            # Active-base damage is deployment state, not invalid user intent.
            # Schema-environment failures likewise propagate before claiming.
            _, base = intake_base(request.base.digest)
            try:
                intent = build_candidate(
                    base,
                    request.patch,
                    candidate_id=request.candidate_version_id,
                    request_schema=request.request_schema,
                )
                if request.request_schema in MANUAL_POLICY_REQUEST_SCHEMAS:
                    from .policy_schema import validate_manual_operation

                    validate_manual_operation(
                        base.document()["sections"].get("login_rules", []),
                        intent.candidate.document()["sections"].get("login_rules", []),
                        request.pk,
                    )
                from .chair_seeding import validate_intents

                validate_intents(request)
                from .request_admission import check_historical_additions

                check_historical_additions(request.base_id, request.patch)
                from parishkit.stewardship.campaigns.admission import (
                    validate_installation,
                )

                validate_installation(
                    intent.candidate.document(), request_id=request.pk
                )
                if (
                    intent.candidate.digest != request.candidate_digest
                    or intent.payload_fingerprint != request.payload_fingerprint
                ):
                    raise ConfigError("Configuration request metadata is inconsistent.")
                from .branding_validation import (
                    validate_installation as validate_branding,
                )

                validate_branding(
                    intent.candidate.document(), actor_id=request.actor_id
                )
                from .integration_selection import (
                    validate_installation as validate_credentials,
                )

                validate_credentials(intent.candidate.document(), request=request)
            except ConfigurationReadinessUnavailable:
                # Retain the exact durable request for a later installer pass;
                # unfinished normalization/replacement is not malformed intent.
                raise
            except ConfigError:
                failure_code = "invalid_candidate"
            if not failure_code:
                # Owning authorization/readiness refusals are not malformed
                # candidate content. Leave their durable intent retryable.
                materializer._campaign_admission()

        if current.state == "staged":
            # Recheck cancellation under the row lock after read-only preflight.
            with transaction.atomic(durable=True):
                locked = ConfigurationChangeRequest.objects.select_for_update().get(
                    pk=request.pk
                )
                current = _status(locked)
                if current.state == "cancelled":
                    return current
                ConfigurationRequestCheckpoint.objects.create(
                    request=locked,
                    sequence=current.sequence + 1,
                    state="validating",
                    actor_id=request.actor_id,
                    correlation_id=correlation_id,
                )
        if failure_code:
            materializer.checkpoint("failed", failure_code=failure_code)
            return _status(request)
        try:
            apply_version(store, materializer, intent.candidate)
        except ActivationRefused:
            _restore_refused(store, materializer._check)
        except ConfigurationHistoryInvalid as error:
            # Deterministic: the same request can never verify against this
            # history, so fail it visibly rather than retrying it forever.
            emit_failure(error, event=Event.INSTALLER_REQUEST_FAILED)
            materializer.checkpoint("failed", failure_code="invalid_candidate")
        except IntegrityError as error:
            # Every check passed, and the database refused all the same. Not
            # counted: an outage or a deadlock (an OperationalError), and the
            # refusal of an interrupted change above, which no check preceded.
            if not _refused_for_good(store, request, refusals):
                raise
            emit_failure(error, event=Event.INSTALLER_REQUEST_FAILED)
            materializer.checkpoint("failed", failure_code="invalid_candidate")
        return _status(request)


def _refused_for_good(store, request, refusals):
    """Whether the database has refused ``request`` long enough to fail it.

    ``refusals`` are the times of the first and the last refusal of the passes
    just before this one, or None. Notes this refusal when it isn't. Never
    while the candidate is still selected: the next pass must put that right.
    """
    now = monotonic()
    first, last = refusals or (now, now)
    if now - last > REFUSED_GAP_SECONDS:
        first = now
    if (
        now - first >= REFUSED_SECONDS
        and _selected_over(store) is None
        and _status(request).state in {"validating", "prepared", "yaml_activated"}
    ):
        return True
    _refused.clear()
    _refused[request.pk] = (first, now)
    return False


def restore_refused(store, *, admit=None):
    """Finish, with no request in hand, a refusal's restore a crash cut short.

    The installer queue selects only resumable requests and a refused request
    is terminal, so an idle installer pass runs this; otherwise the deployment
    would stay incoherent, every Admin page refused and no new request able
    to be recorded, until an operator intervened. The pass runs every few
    seconds for the life of the service, so it costs one small manifest read
    and one pointer read while file and database agree; only a disagreement
    admits the service again, takes the installation lock and restores.
    """
    if _selected_over(store) is None:
        return
    if admit is not None:
        admit()
    with installation_lock() as guard:
        _restore_refused(store, guard.check)


def _selected_over(store):
    """The manifest reference and pointer digest, or None while they agree."""
    reference = store.manifest_reference()
    active_digest = SystemConfiguration.objects.values_list(
        "active_configuration__digest", flat=True
    ).first()
    if reference is None or active_digest is None or reference[1] == active_digest:
        return None
    return reference, active_digest


def _restore_refused(store, check):
    """Select the base YAML again after an activation refused its request.

    The refusal, of the actor who is no longer an Administrator or of a
    Chairperson confirmation the source no longer supports, is recorded
    inside the activation transaction, before the restore, so a crash between
    the two leaves a failed request's candidate selected over an unchanged
    base. Every install, and every idle installer pass, finishes that
    restore, as an exceptional abort's recovery does; until then no other
    request can proceed, since its base is not what the file names. `check`
    is the installation lock's connection check.
    """
    check()
    selected = _selected_over(store)
    if selected is None:
        return
    (version_id, _), active_digest = selected
    for refused in ConfigurationChangeRequest.objects.filter(
        candidate_version_id=version_id, base__digest=active_digest
    ):
        status = _status(refused)
        if status.state == "failed" and status.failure_code in {
            "actor_unauthorized",
            "invalid_candidate",
        }:
            store.select(store.read_version(refused.base_id))
            check()
            return


def interrupted_upgrade(store):
    """The users upgrade (#952) stopped between its YAML switch and activation.

    That is an ``operator_upgrade`` request whose candidate the manifest
    names over its unchanged base, still ``prepared`` or ``yaml_activated``,
    with no activation recorded: a crash or a lost connection cut the
    upgrade short before it could record any failure. Returns the request,
    or None for any other state.
    """
    selected = _selected_over(store)
    if selected is None:
        return None
    (version_id, _), active_digest = selected
    request = ConfigurationChangeRequest.objects.filter(
        authority="operator_upgrade",
        candidate_version_id=version_id,
        base__digest=active_digest,
    ).first()
    if (
        request is None
        or _status(request).state not in {"prepared", "yaml_activated"}
        or ConfigurationActivation.objects.filter(request=request).exists()
    ):
        return None
    return request


def interrupted_upgrade_message(request):
    """Tell the operator how to finish or undo an interrupted users upgrade."""
    return (
        f"The users upgrade (operation {request.request_key}) stopped after "
        "selecting its configuration. Run upgrade-users again with that "
        "operation ID to resume it, or recover-admin to restore the "
        "previous configuration."
    )


def abandon_interrupted_upgrade(store, *, correlation_id):
    """Fail an interrupted users upgrade and select its base again (#952).

    Offline Admin-access recovery runs this first, so a users upgrade that
    stopped before activating can never lock everyone out: the database
    still holds the base, so recording the request failed and selecting
    the base manifest again loses nothing. The failure is committed before
    the manifest changes, under the installation lock, exactly like a
    refused activation, so a crash in between is finished by the same
    restore (``_restore_refused``). Returns the abandoned request, or None.
    """
    request = interrupted_upgrade(store)
    if request is None:
        return None
    materializer = DatabaseMaterializer(
        store, actor_id=None, correlation_id=correlation_id, request=request
    )
    with materializer.lock():
        # Judged again under the lock, before anything is written.
        if getattr(interrupted_upgrade(store), "pk", None) != request.pk:
            return None
        materializer.checkpoint("failed", failure_code="invalid_candidate")
        _restore_refused(store, materializer._check)
    return request


def coherent_configuration(store):
    """Check file/DB agreement, not whole-application readiness or authorization.

    Two manifest reads detect a concurrent selection. Callers performing a
    mutation must also hold their owning workflow's admission/serialization
    guard; a successful point-in-time read is not a reusable readiness token.
    """
    from parishkit.stewardship.request_scope import verified_configurations

    selected = store.active()
    runtime = SystemConfiguration.objects.first()
    if (
        selected is None
        or runtime is None
        or runtime.active_configuration_id != selected.version_id
    ):
        # A selection one activation ahead is a change in progress (#429);
        # only then is the active digest read, so the common path is unchanged.
        active = None if runtime is None else runtime.active_configuration
        raise authority_mismatch(
            selected,
            getattr(active, "digest", None),
            "Configuration is incomplete or requires recovery.",
            active_schema=getattr(active, "validation_schema", None),
        )
    # Within one web request, the immutable corpus of an unchanged selection is
    # verified once (request_scope). The live selection above and the second
    # manifest read below still run on every call.
    remembered = verified_configurations()
    key = (selected.version_id, selected.digest)
    snapshot = remembered.get(key) if remembered is not None else None
    if snapshot is None or snapshot.pk != runtime.active_configuration_id:
        snapshot, version = intake_base(selected.digest)
        if snapshot.pk != runtime.active_configuration_id or version != selected:
            raise ConfigError("Configuration is incomplete or requires recovery.")
    if store.manifest_reference() != key:
        # The selection moved during this read: usually a change that has just
        # begun, judged as the first check above judges it (#3753).
        raise authority_mismatch(
            store.active(),
            snapshot.digest,
            "Configuration is incomplete or requires recovery.",
            active_schema=snapshot.validation_schema,
        )
    if remembered is not None:
        remembered[key] = snapshot
    # Reuse the exact projection instance just verified, including its prefetch
    # cache. Downstream policy reads must not reload the same immutable corpus.
    runtime.active_configuration = snapshot
    return runtime
