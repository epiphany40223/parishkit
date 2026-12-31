"""Admin intent and current-credential preparation, without SMTP or private keys."""

from uuid import UUID

from django.db import connection
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.accounts.cryptography import (
    GeneralKeyring,
    TokenPublicKeyring,
)
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.deliverability_recovery import message_remade
from parishkit.stewardship.campaigns.family_schedule_planning import _planning_scope
from parishkit.stewardship.campaigns.family_send_stop import (
    message_invitation_after_reminder,
    message_send_stopped,
)
from parishkit.stewardship.campaigns.restore_review import message_overtaken
from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.reports.models import ReportEmailCoverageDecision
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    UserFacingDenied,
    UserFacingStale,
    stale_page,
)

from .delivery_admin import authorize, evidence_note
from .delivery_metadata import EVIDENCE_PURPOSES, NOTICE_ACTIONS, PURPOSES
from .delivery_reads import (
    CHANGE_WAITING_TEXT,
    CHANGE_WAITS_FOR,
    COUNT_ACTIONS,
    INVITATION_AFTER_REMINDER_TEXT,
    LATER_REMINDER_TEXT,
    NEWER_INVITATION_TEXT,
    RECIPIENT_LEAVING_TEXT,
    SEND_STOPPED_TEXT,
    coverage_undecided,
    overtaken_change,
    recipient_leaving,
)
from .delivery_resolution_models import ACTIONS, DeliveryResolution
from .family_dispatch_grants import METADATA_FIELDS
from .family_mail_credentials import seal_current_credentials
from .family_mail_inputs import load_family_mail_source
from .family_mail_rendering import current_render
from .models import TaskRun
from .outbox_models import OutboxMessage
from .outbox_validation import DeliveryIdentity
from .storage import retry_failed


class SendStopped(UserFacingStale):
    """A resend of a Family email whose send an Administrator stopped (#531).

    The stop covers the whole send, so dispatch would only cancel the
    email; Sent mail refuses it instead,
    with ``SEND_STOPPED_TEXT`` (HTTP 409, ``stale_version`` with the reason
    ``send_stopped``). Send to the rest (#2546), the deliberate whole-send
    way, or a schedule edit emails the Families a stop skipped; the
    Administrator kept this refusal (2026-12-02), so a stop is never undone
    one Family at a time.
    """

    def __init__(self):
        """The one refusal, with its closed reason."""
        super().__init__(SEND_STOPPED_TEXT, reason="send_stopped")


class InvitationAfterReminder(SendStopped):
    """A resend of a reminder email that planning cancelled because the
    Family's invitation reached it after a stopped reminder's time (#2563).

    The Family skips that reminder (the Administrator's rule: no reminder
    before the invitation), so Sent mail refuses a resend, as for a stopped
    send's email, with
    ``INVITATION_AFTER_REMINDER_TEXT`` (HTTP 409, ``stale_version`` with
    the reason ``invitation_after_reminder``). A subclass, so every place
    that answers a stopped send's refusal answers this one too.
    """

    def __init__(self):
        """The one refusal, with its closed reason."""
        UserFacingStale.__init__(
            self, INVITATION_AFTER_REMINDER_TEXT, reason="invitation_after_reminder"
        )


class LaterReminder(SendStopped):
    """A resend of a reminder once a later one reached the Family (#4143).

    It would arrive out of order, as after a restore (#757), so Sent mail
    refuses it with ``LATER_REMINDER_TEXT`` (HTTP 409, ``stale_version`` with
    the reason ``later_reminder``). A subclass, so every place that answers a
    stopped send's refusal answers this one too.
    """

    def __init__(self):
        """The one refusal, with its closed reason."""
        UserFacingStale.__init__(self, LATER_REMINDER_TEXT, reason="later_reminder")


class NewerInvitation(SendStopped):
    """A resend of an invitation that planning has made again since (#4454).

    Dispatch sends only the newest, so this one would wait until the campaign
    closes. Sent mail refuses it with ``NEWER_INVITATION_TEXT`` (HTTP 409,
    ``stale_version`` with the reason ``newer_invitation``); if the newer one failed
    too, that one can be sent again. A subclass, so every place that answers a
    stopped send's refusal answers this one too.
    """

    def __init__(self):
        """The one refusal, with its closed reason."""
        UserFacingStale.__init__(self, NEWER_INVITATION_TEXT, reason="newer_invitation")


class ChangePending(SendStopped):
    """A failed email tried again while a confirmed change to the campaign's email
    waits to be applied (#3734, #4122).

    The email would go out with the old text or address, or be cancelled when the
    change is applied although the Administrator was told that it is being sent.
    Only a change of the email's own schedule replaces the failed email; after any
    other it can be tried again. ``change`` is the ``MailWait``, for a page that can
    name it. A subclass of ``SendStopped``, so its own words are shown (HTTP 409).
    """

    def __init__(self, change=None, text=CHANGE_WAITING_TEXT):
        """The one refusal, with its closed reason."""
        UserFacingStale.__init__(self, text, reason="change_waiting")
        self.change = change


class RecipientLeaving(SendStopped):
    """A report email sent again by hand although a change not applied yet takes its
    recipient away (#4137, #4144): out of the report, by a removal from Users or a new
    role there, or with the report.

    That person must not get it, however long the change waits, and nothing can call
    an email back. The report's other recipients' emails can be sent again. A
    subclass of ``SendStopped``, so its own words are shown (HTTP 409).
    """

    def __init__(self):
        """The one refusal, with its closed reason."""
        UserFacingStale.__init__(
            self, RECIPIENT_LEAVING_TEXT, reason="recipient_leaving"
        )


class SendAgainUnavailable(UserFacingDenied):
    """An email that can't be sent again now, such as after mail was paused or its
    Family answered (``_prepare``, #4296).

    It stays a ``PermissionError``, so a bulk Send again and the command scope still
    check first whether the Administrator lost access, which has its own answer.
    Sent mail answers 409 (``not_available``), not the page about permission.
    """

    def __init__(self):
        """The one refusal, with its closed reason."""
        super().__init__(
            _(
                # Not "nothing was sent": an earlier try may have arrived (#4332).
                "This email can't be sent again right now, so it was not sent again. "
                "Open the email to see why."
            ),
            reason="send_again_unavailable",
        )


def refuse_overtaking(campaign_id, despite=None):
    """Refuse to have an email of the campaign made or sent by hand now while a
    confirmed change to its email waits (``ChangePending``, #4129).

    ``despite`` is the id of the overdue change that the page warned of: that one
    holds nothing back. Another overdue one doesn't either, but the person was not
    told of it, so the page is out of date. The caller holds the work lock, which
    recording a change and applying it both take.
    """
    change = overtaken_change(campaign_id)
    if change is None or str(change.request_id) == despite:
        return
    if not change.overdue:
        raise ChangePending(change)
    raise stale_page()


def _change_holds(message, despite=None):
    """Whether a waiting change holds back a retry of ``message``: not one that
    nothing holds and that still isn't applied after 20 minutes, which may never be,
    nor ``despite``, the change that the person was warned of and went on without.

    Read under the work lock, which recording a change and applying it both
    take, so the answer holds until the caller commits.
    """
    change = overtaken_change(message.campaign_id)
    return (
        change is not None
        and not change.overdue
        and (despite is None or str(change.request_id) != despite)
    )


def _identity(message):
    """Construct the existing immutable scope without reading sealed payloads."""
    return DeliveryIdentity(
        scope_id=message.campaign_id,
        **{
            field: getattr(message, field)
            for field in DeliveryIdentity.__dataclass_fields__
            if field != "scope_id"
        },
    )


def _prepare(message, *, general, public, public_origin):
    """Re-read source, template and retained credential references inside the lock."""
    if message is not None and message.purpose == "receipt":
        return _prepare_receipt(message)
    if message is not None and message.purpose == "family_test":
        # A chosen-Family test is Testing-only evidence; it is never resent.
        # Cleanup at go-live deletes it, so leaving it unsettled has no cost
        # beyond blocking cleanup until an Admin records the outcome.
        raise PermissionError("Family tests cannot be resent or retried.")
    if message is not None and message.purpose == "admin_report_test":
        # A report email test (#2036) is settled from evidence only, as a
        # chosen-Family test is; the Administrator sends another instead.
        raise PermissionError("Report email tests cannot be resent or retried.")
    if message is not None and message.purpose in {
        "daily_digest",
        "weekly_digest",
        "admin_report",
    }:
        return _prepare_digest(message)
    if (
        not isinstance(general, GeneralKeyring)
        or not isinstance(public, TokenPublicKeyring)
        or not isinstance(public_origin, str)
        or not public_origin
    ):
        raise ValueError(
            "Retry preparation requires current public/general keys and origin."
        )
    if message.credential_namespace != "production":
        # Testing mail from before #205: its credential no longer exists.
        raise PermissionError(
            "This Testing email was made before Testing used the Families' real "
            "codes and links, so it can't be sent again."
        )
    scope, epoch = _planning_scope(message.campaign_id)
    if scope.runtime.mode != message.mode or (
        message.mode == "testing" and epoch.pk != message.rehearsal_epoch_id
    ):
        raise PermissionError("This delivery belongs to an earlier scope.")
    if (
        message.mode == "production"
        and scope.campaign.delivery_paused
        and not _resolving_unknown(message)
    ):
        raise PermissionError("Resume campaign delivery before authorizing a retry.")
    occurrence = ScheduleOccurrence.objects.select_related(
        "revision", "definition"
    ).get(pk=message.semantic_key)
    if occurrence.revision_id != occurrence.definition.current_revision_id:
        raise PermissionError("This delivery schedule has been replaced.")
    if (
        message.mode == "production"
        and occurrence.production_cycle != scope.campaign.production_cycle
    ):
        raise PermissionError("This delivery belongs to an earlier scope.")
    family = FamilyCampaign.objects.get(pk=message.family_id)
    source = load_family_mail_source(family)
    if not source.recipients.status.email_deliverable:
        raise PermissionError("No current deliverable recipient is available.")
    if not _retry_admitted(message):
        raise PermissionError("The database does not admit this retry now.")
    identity = _identity(message)
    render = current_render(
        identity,
        UUID(occurrence.revision.values["template_version"]),
        scope,
        source,
        public_origin=public_origin,
    )
    sealed = seal_current_credentials(
        identity=identity,
        render=render,
        campaign=scope.campaign,
        family=family,
        general=general,
        public=public,
    )
    # JSON transports UUID metadata as canonical strings; nothing here is logged
    # or sent to a browser. SQL consumes/scrubs the ephemeral input before INSERT.
    return {
        "render": {
            key: str(value) if isinstance(value, UUID) else value
            for key, value in render.fields().items()
        },
        "sealed": {
            key: str(value) if isinstance(value, UUID) else value
            for key, value in sealed.fields().items()
        },
    }


def _resolving_unknown(message):
    """Whether a pause may still admit this retry: the resend of an unknown delivery.

    Resume refuses while any delivery is unknown, so fencing its resend too would
    deadlock a paused campaign. The resent message returns to pending, where the
    pause hold keeps it unsent until resume.
    """
    return message.state == "delivery_unknown"


def _retry_admitted(message):
    """The database's own rule for a retry, which the email's page shows too.

    The insert's trigger asks it again and refuses what it doesn't admit, such as
    after the Family answered. Asked first, that refusal is known to be the email's
    own state and not some other database error (#4296).
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_delivery_retry_admitted_v1(%s)", [message.pk]
        )
        return cursor.fetchone()[0] is True


def _prepare_receipt(message):
    """Request a database-owned seed; Web cannot author a receipt delivery body."""
    from .receipt_dispatch import receipt_disposition

    disposition = receipt_disposition(message, paused_ok=_resolving_unknown(message))
    if disposition is not None or not _retry_admitted(message):
        raise PermissionError("Receipt retry is not currently admitted.")
    return {"receipt": True}


def _prepare_digest(message):
    """Request only a fixed database seed, never read or author the report body."""
    queries = {
        "daily_digest": "SELECT stewardship_daily_dispatch_live_v1(%s,%s)",
        "weekly_digest": "SELECT stewardship_weekly_dispatch_live_v1(%s,%s)",
        "admin_report": "SELECT stewardship_report_email_dispatch_live_v1(%s,%s)",
    }
    with connection.cursor() as cursor:
        cursor.execute(
            queries[message.purpose], [message.pk, _resolving_unknown(message)]
        )
        if cursor.fetchone()[0] is not True:
            raise PermissionError("Digest retry is not currently admitted.")
    return {message.purpose: True}


def resolve_delivery(
    store,
    user_id,
    *,
    message_id,
    command_id,
    expected_version,
    action,
    note,
    duplicate_acknowledged=False,
    general=None,
    public=None,
    public_origin=None,
    preparation_inputs=None,
    despite=None,
):
    """Bind one explicit command and all of its domain effects in a short commit.

    The Web service has no outbox UPDATE grant. A closed insert trigger validates
    this intent independently and owns its exact message/occurrence changes.
    Replays compare retained intent before any random re-sealing or retry work.

    ``count_delivered`` and ``count_unsent`` (#1872) settle an earlier
    report email that was once unknown and then cancelled, which a later
    send of its report would otherwise wait on for good. Each is recorded
    as an evidence note (the journal's ``note``, which changes nothing)
    plus a ``ReportEmailCoverageDecision`` of the same id, in this one
    commit; the decision's own guard (frozen file 0164) admits it. A
    replay finds both and returns the note.

    An operational or security notice (#2295) or a Ministry leader email
    (#2300), ``EVIDENCE_PURPOSES``, takes only ``NOTICE_ACTIONS``: a note,
    or settling an unknown outcome from evidence (``accept``,
    ``confirm_unsent``). It is never sent again from here (a new leader
    email comes from applying the Email Ministry leaders review again), so
    any other action is refused (``PermissionError``) before anything is
    prepared; the guard (frozen files 0190 and 0191) refuses it too.

    ``despite`` is the id of an overdue change to the campaign's email that a
    bulk review warned of (#4122): it doesn't hold these retries again.
    """
    if any(not isinstance(value, UUID) for value in (user_id, message_id, command_id)):
        raise ValueError("Resolution requires canonical identities.")
    if (
        type(expected_version) is not int
        or not 1 <= expected_version <= 2**63 - 1
        or type(action) is not str
        or action not in ACTIONS + tuple(COUNT_ACTIONS)
    ):
        raise ValueError("Invalid resolution version or action.")
    if type(duplicate_acknowledged) is not bool or duplicate_acknowledged != (
        action == "resend"
    ):
        raise ValueError(
            "Resending requires an explicit duplicate-risk acknowledgement."
        )
    if preparation_inputs is not None and (
        not callable(preparation_inputs)
        or any(value is not None for value in (general, public, public_origin))
    ):
        raise ValueError("Use one unambiguous preparation input source.")
    decision = COUNT_ACTIONS.get(action)
    intent = dict(
        actor_id=user_id,
        message_id=message_id,
        expected_version=expected_version,
        # A coverage decision's journal entry is its evidence note.
        action="note" if decision else action,
        evidence_note=evidence_note(note),
        duplicate_acknowledged=duplicate_acknowledged,
    )
    with work_transaction():
        authorize(store, user_id)
        previous = DeliveryResolution.objects.filter(pk=command_id).first()
        if previous is not None:
            if (
                any(
                    getattr(previous, field) != value for field, value in intent.items()
                )
                or _decided(command_id) != decision
            ):
                raise ValueError("Resolution command is already bound.")
            return previous
        message = OutboxMessage.objects.only(*METADATA_FIELDS).get(
            pk=message_id, purpose__in=PURPOSES + EVIDENCE_PURPOSES
        )
        if message.purpose in EVIDENCE_PURPOSES and action not in NOTICE_ACTIONS:
            raise PermissionError("Settled from evidence only; never resent here.")
        if message.version != expected_version:
            raise StaleRecordError("Delivery changed; review it again.")
        latest = (
            TaskRun.objects.filter(root_id=message.task_id)
            .order_by("-retry_sequence")
            .first()
        )
        preparation, next_task_id = None, None
        retry = action in {"resend", "retry_failed", "retry_unsent"}
        if decision is not None:
            # Neither decision sends, so no delivery execution is involved:
            # a cancelled email's task may have ended any way. Only a report
            # email that can take one is offered it (the page's offers).
            if not coverage_undecided(
                dict(id=message.pk, purpose=message.purpose, state=message.state)
            ):
                raise StaleRecordError(
                    "This action does not match the current delivery state."
                )
        elif action != "note" and (latest is None or latest.state != "failed"):
            raise StaleRecordError(
                "Wait for the delivery worker to finish recording its result."
            )
        expected_states = {
            "note": {
                "pending",
                "retry_wait",
                "submitting",
                "delivery_unknown",
                "delivered",
                "permanent_failure",
                "cancelled",
            },
            "accept": {"delivery_unknown"},
            # The provider's own evidence shows the attempt was not sent. Like
            # accept it neither prepares nor sends, so it needs no resend
            # admission and settles the attempt as a definitive failure.
            "confirm_unsent": {"delivery_unknown"},
            "resend": {"delivery_unknown"},
            "retry_failed": {"permanent_failure"},
            # Includes an attempt definitively not accepted by the provider;
            # delivery_unknown always requires explicit duplicate-risk consent.
            "retry_unsent": {"pending", "retry_wait"},
        }
        if decision is None and message.state not in expected_states[action]:
            raise StaleRecordError(
                "This action does not match the current delivery state."
            )
        # A reminder that a later one overtook is not sent again (#4143). An email
        # is handed to the mail service under this lock too, so none slips in
        # between. Before the stop, whose words name Send to the rest: that
        # leaves the Family out (#4145).
        if retry and message_overtaken(message.pk):
            raise LaterReminder()
        # Nor a stopped send's email (#531): checked under the
        # work-order lock a stop also takes, so a stop and a resend are
        # ordered.
        if retry and message_send_stopped(message.pk):
            raise SendStopped()
        # Nor a reminder the Family skips because its invitation came after
        # a stopped reminder's time (#2563).
        if retry and message_invitation_after_reminder(message.pk):
            raise InvitationAfterReminder()
        # Nor an invitation of which planning made a newer one, perhaps after the
        # page was drawn (#4454): planning takes this lock too.
        if retry and message.purpose == "initial" and message_remade(message.pk):
            raise NewerInvitation()
        # Nor a report email to somebody whom a waiting change takes out of the report
        # (#4137), also one that is Not sure it arrived (#4144): the other answers
        # settle that. Read here as well as on the page, since the change may have been
        # recorded after the page was drawn.
        if retry and recipient_leaving(message.pk, message.purpose):
            raise RecipientLeaving()
        # Nor a failed one while a change to the campaign's email waits (#3734,
        # #4122). Settling one that is Not sure it arrived stays possible, also
        # by a resend: it may be what the change waits for.
        if action in CHANGE_WAITS_FOR and _change_holds(message, despite):
            raise ChangePending()
        correlation_id = command_id
        if retry:
            inputs = (
                preparation_inputs(message.purpose)
                if preparation_inputs is not None
                else dict(
                    general=general,
                    public=public,
                    public_origin=public_origin,
                )
            )
            try:
                preparation = _prepare(message, **inputs)
            except PermissionError as error:
                # The email's own state, never the Administrator's permission.
                raise SendAgainUnavailable() from error

            def admit_retry(candidate, status):
                """Retry this immutable root under current Admin authority."""
                authorize(store, user_id)
                return candidate == "explicit_retry" and status.run_id == latest.pk

            next_task_id = retry_failed(
                run_id=latest.pk,
                command_id=command_id,
                actor_id=user_id,
                correlation_id=correlation_id,
                admit=admit_retry,
            ).run_id
        receipt = DeliveryResolution.objects.create(
            id=command_id,
            correlation_id=correlation_id,
            **intent,
            previous_task_id=latest.pk if intent["action"] != "note" else None,
            retry_task_id=next_task_id,
            preparation=preparation,
        )
        receipt.preparation = None
        if decision is not None:
            ReportEmailCoverageDecision.objects.create(
                id=command_id,
                correlation_id=command_id,
                actor_id=user_id,
                message_id=message_id,
                decision=decision,
            )
        return receipt


def _decided(command_id):
    """The coverage decision recorded with a resolution, or None (#1872)."""
    return (
        ReportEmailCoverageDecision.objects.filter(pk=command_id)
        .values_list("decision", flat=True)
        .first()
    )
