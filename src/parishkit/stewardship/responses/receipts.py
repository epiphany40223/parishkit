"""Final-submit receipt allocation: local atomic writes only, never provider I/O."""

from uuid import uuid4

from parishkit.stewardship.accounts.configuration_models import AppliedIntegration
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.jobs.family_mail_inputs import load_family_mail_source
from parishkit.stewardship.jobs.storage import enqueue
from parishkit.stewardship.sender_name import configured_sender_name

from .models import SubmissionReceiptOccurrence


def receipt_sender(receipt, configuration_id, *, held=False):
    """The From name and address of a queued receipt, or None when none is sent.

    The Family's Thank You page names who the confirmation email comes from
    (#3092), so the Family knows what to look for, and says nothing about an
    email when no receipt was queued (no deliverable address) or no outgoing
    mail is configured to send one. Only the configured From is returned,
    which every campaign email already shows; the recipients are never
    returned, so the page reveals no address the form did not show. Testing
    queues the same receipt, routed to the Testing recipient, so the page
    reads the same in both modes (#289).

    ``held`` is the campaign's delivery pause, read in the submitting
    transaction: a receipt queued while delivery is paused waits for resume,
    so the page says the email will be sent rather than that it is on its
    way. A mail sender's SYSTEMIC halt is not known here (the mail consumers
    record it on their own schedule, and it may lift at any moment), so it
    does not change the words.
    """
    if receipt.disposition != "queued":
        return None
    settings = (
        AppliedIntegration.objects.filter(
            configuration_id=configuration_id, kind="email"
        )
        .values_list("settings", flat=True)
        .first()
    )
    if not settings or not settings.get("sender"):
        return None
    return {
        "name": configured_sender_name(configuration_id),
        "address": settings["sender"],
        "held": held,
    }


def create_submission_receipt(submission, *, family):
    """Commit one concrete outbox item or a current-source no-recipient outcome.

    This composes inside final Submit's transaction. The narrow receipt command
    creates a non-sendable seed render without accepting any Web-supplied body.
    MAIL renders the final content from public facts and cannot read answers.
    The SQL guard consumes preparation and independently verifies all bindings.
    """
    require_work_order()
    source = load_family_mail_source(family)
    message_id, preparation = None, None
    if source.recipients.deliverable:
        message_id = uuid4()
        task = enqueue(
            task_type="outbox_delivery",
            domain_request_id=message_id,
            actor_id=family.pk,
            correlation_id=submission.correlation_id,
            idempotency_key=message_id,
            admit=lambda action, candidate: (
                action == "enqueue"
                and candidate.domain_request_id == message_id
                and candidate.state == "queued"
            ),
        )
        preparation = {"task_id": str(task.run_id)}
    row = SubmissionReceiptOccurrence.objects.create(
        submission=submission,
        disposition="queued" if message_id else "no_deliverable_recipient",
        outbox_id=message_id,
        preparation=preparation,
        actor_id=family.pk,
        correlation_id=submission.correlation_id,
    )
    # Do not leave the consumed command available through the returned ORM row.
    row.preparation = None
    return row
