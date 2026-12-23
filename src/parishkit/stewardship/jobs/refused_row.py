"""Halt a send whose emails the mail service refuses one after another (#3744).

A refusal can speak of the email or its sender rather than of an address
(``smtp_replies.message_refusal``): the text is taken for spam, say, or a
policy is against the sender. One such refusal is that email's own trouble.
The same for ``ROW`` different Families in a row, with no email accepted in
between, is a wall that waiting won't move, so it halts Family mail as a
refused configuration does.

**The rule.** Halt when the emails of ``ROW`` different Families, each refused
for the first time, were handed over within the last hour (``WINDOW``), after
the last accepted email and after the last halt.

**Whose emails.** Those the Family mail senders send, which the halt holds
(``PURPOSES``), for one provider identity (the sender's settings and key).
Only an email to a Family counts, and a Family counts once. An accepted one of
any of these purposes ends the row; a limit, an outage, a temporary refusal, a
bad address or an uncertain outcome neither counts nor ends it.

**Only an email's first refusal.** An email refused for now is tried again for
about 17 hours. Once a good send is over, the few emails that were refused in
it are all that is left, so their later tries come one after another and would
halt all mail, most likely at night. They say nothing new; a real wall also
refuses emails never refused before. The same goes for an email that somebody
sent again by hand: it is the same message, and sending the handful that
failed again together must not stop everybody else's mail. Whoever does that
finds the result on Sent mail.

**Only the last hour, and only since the last halt.** Two refusals of last
week and one of today are no row. After an Administrator clears a halt (or the
worker restarts), the refusals that led to it are used up: three more
Families must be refused, so one refusal never halts again by itself.

**Two senders.** Both processes store every outcome under the work-order lock,
so the row is counted there, as an outcome is stored (``judge``), from the
stored outcomes of both. Outcomes are stored a batch at a time, so their exact
order between the processes is not known. Doubt never halts: a refusal counts
only if its email was handed over after the last accepted one was stored, and
if it was stored before any email whose outcome is still open was handed over.
The last halt is treated as an acceptance is. A send that meets the wall
halfway therefore loses a few more emails than ``ROW``, about ten, before it
halts.

The refusal that completes the row is stored as SYSTEMIC, whose trigger raises
the ``mail_provider_failed`` alert, and then the circuit halts. That alert's
incident ends only once Family mail is accepted again
(``mail_health.observe_mail_health``).
"""

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from django.db import transaction

from parishkit.stewardship.family_delivery import (
    FamilyDeliveryStatus,
    ProviderHealth,
    stored_refusal,
)

# How many different Families in a row halt sending. One Family's odd data or
# two refusals by chance never do.
ROW = 3
# How long a refusal counts, from when its email was handed over.
WINDOW = timedelta(hours=1)
# What the Family mail senders send, and so what their halt holds. Leader
# emails, alerts and security notices have senders and circuits of their own:
# they don't count, and an accepted one (the alert about this very halt, say)
# doesn't end a row.
PURPOSES = (
    "initial",
    "reminder",
    "receipt",
    "family_test",
    "admin_report",
    "admin_report_test",
)
# The newest stored refusals looked at; a row is settled long before.
_LOOK_BACK = 50


@dataclass(frozen=True)
class Refused:
    """One stored refusal: its Family, and when it was handed over and stored."""

    family: UUID
    began: datetime
    ended: datetime


@dataclass(frozen=True)
class RefusedRow:
    """A full row: how many different Families, and the last refusal's code."""

    families: int
    code: str


def row_start(ended, now):
    """The earliest hand-over that counts: ``WINDOW`` before ``now``, or
    ``ended``, when the last row was ended (None for never), if later."""
    start = now - WINDOW
    return start if ended is None else max(start, ended)


def families_in_row(refusals, *, since, undecided=None):
    """The different Families refused in a row, given both senders' outcomes.

    ``refusals`` are first refusals, ``since`` is their ``row_start``, and
    ``undecided`` when the first email whose outcome is still open was handed
    over, or None. See the module's "Two senders" for the rule.
    """
    return {
        row.family
        for row in refusals
        if row.began >= since and (undecided is None or row.ended <= undecided)
    }


def _refused(events):
    """Those of ``events`` that store a refusal of the email or its sender."""
    return events.filter(
        previous_state="submitting", evidence_note__contains='"refused_reply":'
    )


def _refused_before(message_id):
    """Whether this email was refused so at an earlier try, also one before
    somebody sent it again: that keeps the message."""
    from .outbox_models import OutboxEvent

    return _refused(OutboxEvent.objects.filter(message_id=message_id)).exists()


def _stored(message):
    """This provider's first refusals in the row so far, and its start.

    An accepted email ends a row, and so does a halt, whatever it was for: a
    result with SYSTEMIC health, stored for either sender.
    """
    from django.db.models import Exists, OuterRef, Q

    from .mail_health import health_filter, observed_results
    from .outbox_models import OutboxEvent
    from .ownership import database_now

    results = observed_results(message.render.configuration_id).filter(
        message__purpose__in=PURPOSES
    )
    ended = (
        results.filter(
            Q(reason="smtp_accepted") | health_filter((ProviderHealth.SYSTEMIC,))
        )
        .values_list("created_at", flat=True)
        .first()
    )
    since = row_start(ended, database_now())
    earlier = _refused(
        OutboxEvent.objects.filter(
            message_id=OuterRef("message_id"), version__lt=OuterRef("version")
        )
    )
    first = _refused(results).filter(
        ~Exists(earlier), message__family__isnull=False, submitted_at__gte=since
    )
    return [
        Refused(family, began, stored)
        for family, began, stored, note in first.values_list(
            "message__family_id", "submitted_at", "created_at", "evidence_note"
        )[:_LOOK_BACK]
        if stored_refusal(json.loads(note).get("stats")) is not None
    ], since


def judge(message_id, result):
    """``result`` as it must be stored, and the ``RefusedRow`` it completes.

    Called under the work-order lock just before the outcome is stored. When
    the refusal completes a row, the result becomes SYSTEMIC (definitely
    unsent, as it was) and the caller halts the circuit once it is stored.
    Otherwise the result is unchanged and the row None. The addresses a
    refusal named are kept either way.

    An error in here is logged and never raised, and its savepoint leaves the
    caller's transaction usable: a definite refusal that couldn't be judged is
    still stored as the refusal it was, never left to recovery as "not sure".
    """
    if result.refused is None or result.status is FamilyDeliveryStatus.SYSTEMIC:
        return result, None
    try:
        with transaction.atomic():
            row = _full_row(message_id, result.refused)
        if row is None:
            return result, None
        return (
            replace(
                result,
                status=FamilyDeliveryStatus.SYSTEMIC,
                health=ProviderHealth.SYSTEMIC,
            ),
            row,
        )
    except Exception as error:
        from parishkit.stewardship.observability import emit_failure

        emit_failure(error)
        return result, None


def _full_row(message_id, code):
    """The ``RefusedRow`` that this email's refusal with ``code`` completes,
    or None."""
    from django.db.models import Min

    from parishkit.stewardship.campaigns.work_locks import require_work_order

    from .outbox_models import OutboxMessage
    from .ownership import database_now

    require_work_order()
    message = OutboxMessage.objects.select_related("render").get(pk=message_id)
    if message.family_id is None or _refused_before(message.pk):
        return None
    refusals, since = _stored(message)
    # Past its deadline an open outcome is a lost worker's: recovery calls it
    # unknown, which neither counts nor ends a row.
    undecided = (
        OutboxMessage.objects.filter(
            state="submitting",
            purpose__in=PURPOSES,
            provider_deadline__gt=database_now(),
        )
        .exclude(pk=message.pk)
        .aggregate(at=Min("submitted_at"))["at"]
    )
    now = Refused(message.family_id, message.submitted_at, database_now())
    families = families_in_row([*refusals, now], since=since, undecided=undecided)
    if len(families) < ROW:
        return None
    return RefusedRow(len(families | {message.family_id}), code)


class BatchRow:
    """Stops a bulk batch at a full row, before its outcomes are stored.

    A batch sends up to a hundred emails and stores their outcomes after the
    last, so waiting for ``judge`` would let the whole batch run against the
    wall. This one only stops launching, and is quick to: the emails left are
    released unsent, with no try spent. Whether sending halts is ``judge``'s
    to say. ``earlier(message_id)`` reads the Families of the row so far, or
    None for an email refused before, which doesn't count; it is called only
    on a refusal. Once this batch had one accepted, the stored row is over.
    """

    def __init__(self, earlier=None):
        """Start with no refusal seen in this batch."""
        self.earlier = earlier_families if earlier is None else earlier
        self.families = set()
        self.accepted = False
        self.full = False

    def note(self, message_id, family_id, result):
        """Take one outcome, in the order the emails were sent."""
        if result.status is FamilyDeliveryStatus.ACCEPTED:
            self.families.clear()
            self.accepted = True
        elif result.refused is not None and family_id is not None:
            earlier = self.earlier(message_id)
            if earlier is None:
                return
            self.families.add(family_id)
            if self.accepted:
                earlier = set()
            self.full = len(self.families | earlier) >= ROW


def earlier_families(message_id):
    """The stored row's Families, or None when this email was refused before.

    Read without a lock, and empty when unreadable. It never raises: a batch
    must go on to record what it has sent.
    """
    from parishkit.stewardship.observability import emit_failure

    from .outbox_models import OutboxMessage

    try:
        with transaction.atomic():
            message = OutboxMessage.objects.select_related("render").get(pk=message_id)
            if _refused_before(message.pk):
                return None
            refusals, since = _stored(message)
        return families_in_row(refusals, since=since)
    except Exception as error:
        emit_failure(error)
        return set()
