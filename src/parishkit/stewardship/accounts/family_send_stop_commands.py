"""Stop this send (#531): an Administrator's preview and confirm.

The Mail queue's Family send panel (in a browser or through ``pk-admin
post mail_queue``) calls these functions with its caller. The preview
names the send the
panel shows (one revision of one invitation or reminder schedule, in the
current mode and Production cycle) and how many of its emails a stop would
keep from going out now; it changes nothing. Confirm records one
``FamilySendStop`` row, whose SQL guard rechecks the Administrator's live
session and the counts, and whose effect skips the send's unused work in
the same transaction (frozen file 0208). The Families the stop skips get
nothing more from this send; only Send to the rest (#2546,
``family_send_rest_commands``) or a later schedule edit emails them. See
the background-processing spec, "Stopping a Family send".
"""

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.core import signing
from django.db import connection
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.family_send_stop import current_epoch, stop_waits
from parishkit.stewardship.campaigns.runtime import _now, campaign_transaction
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.send_progress import count_send, read_send
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    CONTROL_PREVIEW_MAX_AGE,
    load_preview,
    return_link,
)

from .admin_editing import editable_configuration, principal
from .sessions import sign_in_instant

SALT = "stewardship-family-send-stop-v1"
# The preview's caution, which the panel draws (``caution``).
CAUTION = _(
    "Email may keep going out while you read this. Confirming stops every "
    "email of this send that has not gone out at that moment and records "
    "the counts. The Families it skips, those who join later and those "
    "whose email failed get nothing from this send until you choose “Send "
    "to the rest”, which the line below the panel then offers."
)
# Its added line for an invitation: planning holds the reminders of a
# Family whose invitation a stop skipped (initial_unfulfilled) until Send
# to the rest (#2546) or a schedule edit makes a new invitation send that
# reaches the Family; then it skips those whose time has passed (#2563).
REMINDERS_WAIT = _(
    "Reminders whose time passes before the invitation reaches them are "
    "skipped for those Families."
)
# How a count that cannot be known yet reads (Families with no email planned
# yet, while the Family population is being refreshed).
NOT_KNOWN = _("not known yet")
# Why a stop is refused, in plain words; each is a stale_version refusal.
NOTHING_TO_STOP = _("There is no Family email send to stop right now.")
SEND_CHANGED = _(
    "This send changed since you looked (it finished, its schedule was "
    "edited or the mode changed). Review it again."
)
ALREADY_STOPPED = _("This send was already stopped.")
# The page adds "Nothing was stopped."
SITE_BUSY = _(
    "Another change is being applied at this moment. Choose Stop this send "
    "again in a few seconds."
)
# While go-live's catch-up is unfinished (``stop_waits``, #3722). The page's
# greyed button gives the same words as its reason (mail-queue-stop-offer.html),
# true too when the preparation failed and waits for its Retry.
STILL_PREPARING = _(
    "No invitation, reminder or report email goes out until all are prepared "
    "after going live. Stop this send is available then. Production activation "
    "shows progress. To hold mail after that, use Pause and resume mail."
)
# The binding's fields and the impact's counts.
_FIELDS = {
    "key",
    "actor",
    "campaign",
    "definition",
    "revision",
    "kind",
    "mode",
    "cycle",
    "runtime_version",
    "observed",
    "expires",
    "impact",
}
IMPACT_KEYS = ("skipped", "cancelled", "sending", "unknown", "busy", "unreached")


class ForeignPreview(PermissionError):
    """A stop preview made by another Administrator (or for another send).

    Its own type, so the Mail queue answers only this refusal as "belongs
    to another Administrator"; any other ``PermissionError`` keeps its
    usual answer.
    """


def caution(kind):
    """The preview's caution for a send of ``kind`` (``initial`` or
    ``reminder``), as one paragraph."""
    lines = (CAUTION, REMINDERS_WAIT) if kind == "initial" else (CAUTION,)
    return " ".join(str(line) for line in lines)


@dataclass(frozen=True)
class StopPreview:
    """What a stop of one send would do now, and the signed binding.

    ``impact`` counts, per IMPACT_KEYS: ``skipped`` emails the stop cancels
    now (``cancelled`` of them already prepared), ``sending`` emails being
    handed to the mail service, ``unknown`` emails not sure they arrived,
    ``busy`` emails a worker is preparing, and ``unreached`` Families
    planning has not reached yet (None while that cannot be known).
    ``retrying`` counts the emails still tried at an address that refused them
    for now, which end as well (#4139). It is not part of the impact: the stop
    settles nothing of them, and each ends at its next turn
    (``jobs.address_retry.retry_disposition``). ``retries_ended`` says that the
    campaign's close already ends them (#4439): only the preview's words read it.
    """

    campaign_id: UUID
    definition_id: UUID
    revision_id: UUID
    kind: str
    mode: str
    cycle: int
    due_at: datetime
    expires_at: datetime
    impact: dict
    token: str
    retrying: int = 0
    retries_ended: bool = False


def _impact(definition, revision, mode, cycle, unreached):
    """The counts a stop applies now (the SQL guard's own definition), plus
    the Families planning still owes the send (``unreached``, None while
    the Family population is being refreshed, so it cannot be known)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_family_send_stop_impact_v1(%s,%s,%s,%s)",
            [definition, revision, mode, cycle],
        )
        value = cursor.fetchone()[0]
    counts = value if isinstance(value, dict) else json.loads(value)
    return {key: int(counts[key]) for key in IMPACT_KEYS[:-1]} | {
        "unreached": None if unreached is None else int(unreached)
    }


def _send(runtime, campaign, now):
    """The send the Family send panel shows, if it can be stopped now.

    Its ``revision_id`` is the one that the stop must name.
    """
    mode = runtime.mode
    cycle = campaign.production_cycle if mode == "production" else 0
    counts = read_send(campaign.pk, mode, cycle, now)
    if counts is None or not counts.stoppable:
        raise StaleRecordError(NOTHING_TO_STOP)
    if stop_waits(campaign.pk, mode):
        raise StaleRecordError(STILL_PREPARING)
    return replace(counts, revision_id=counts.stop_revision_id or counts.revision_id)


def preview(caller, service):
    """Sign what a stop of the panel's send would do now; change nothing.

    Who may stop a send is who may pause live delivery (``principal``'s
    ``configure``). Refused (``StaleRecordError``) when no send can be
    stopped: nothing left to stop, the one shown already stopped, or go-live's
    catch-up still unfinished (``STILL_PREPARING``).
    """
    with work_transaction():
        actor = principal(caller, service)
        runtime = editable_configuration(service)
        campaign = runtime.current_campaign
        if campaign is None:
            raise StaleRecordError(NOTHING_TO_STOP)
        now = _now()
        counts = _send(runtime, campaign, now)
        due_at = (
            ScheduleDefinition.objects.select_related("current_revision")
            .get(pk=counts.definition_id)
            .current_revision.due_at
        )
        impact = _impact(
            counts.definition_id,
            counts.revision_id,
            counts.mode,
            counts.cycle,
            counts.unplanned,
        )
        expires = now + timedelta(minutes=5)
        binding = {
            "key": str(uuid4()),
            "actor": str(actor.identity),
            "campaign": str(campaign.pk),
            "definition": str(counts.definition_id),
            "revision": str(counts.revision_id),
            "kind": counts.kind,
            "mode": counts.mode,
            "cycle": counts.cycle,
            "runtime_version": runtime.version,
            "observed": now.isoformat(),
            "expires": expires.isoformat(),
            "impact": impact,
        }
        return StopPreview(
            campaign_id=campaign.pk,
            definition_id=counts.definition_id,
            revision_id=counts.revision_id,
            kind=counts.kind,
            mode=counts.mode,
            cycle=counts.cycle,
            due_at=due_at,
            expires_at=expires,
            impact=impact,
            token=signing.dumps(binding, salt=SALT),
            retrying=counts.retrying,
            retries_ended=counts.retries_ended,
        )


def binding(token):
    """The signed binding of a preview token, checked for shape only.

    No lifetime here, so an exact replay still finds its stop; ``confirm``
    checks the five minutes for a new one. Tampered or foreign tokens raise
    ``BadSignature``; a malformed one ``ValueError``.
    """
    if type(token) is not str or len(token) > 16384:
        raise ValueError("Invalid send stop preview.")
    value = signing.loads(token, salt=SALT)
    if type(value) is not dict or set(value) != _FIELDS:
        raise ValueError("Invalid send stop preview.")
    impact = value["impact"]
    if (
        type(impact) is not dict
        or set(impact) != set(IMPACT_KEYS)
        # Only the Families with no email planned yet may be unknown (None).
        or any(
            (type(item) is not int or item < 0)
            and not (key == "unreached" and item is None)
            for key, item in impact.items()
        )
        or type(value["cycle"]) is not int
        or type(value["runtime_version"]) is not int
        or value["kind"] not in {"initial", "reminder"}
        or value["mode"] not in {"testing", "production"}
    ):
        raise ValueError("Invalid send stop preview.")
    return value


def confirm(caller, service, *, token):
    """Record the stop the preview names; return ``(stop, created)``.

    Runs in the campaign's own transaction, under the campaign and
    work-order locks the SQL guard requires, so the counts it records are
    exactly what its effect applies at that moment (they may differ from
    the preview's while the send moves). An exact replay of the same
    preview returns the stop it made (``created`` False). Refused with
    ``StaleRecordError`` when the preview expired, the send changed or
    finished, it was already stopped, or go-live's catch-up is unfinished
    (``stop_waits``, read under those same locks, which go-live also takes to
    create one); ``ForeignPreview`` when the preview is another
    Administrator's.
    """
    value = binding(token)
    campaign_id = UUID(value["campaign"])
    with campaign_transaction(campaign_id, correlation_id=current_correlation()) as (
        campaign,
        runtime,
    ):
        actor = principal(caller, service)
        if value["actor"] != str(actor.identity):
            raise ForeignPreview("The send stop preview belongs to another scope.")
        key = UUID(value["key"])
        previous = FamilySendStop.objects.filter(pk=key).first()
        if previous is not None:
            if (str(previous.definition_id), str(previous.revision_id)) != (
                value["definition"],
                value["revision"],
            ):
                raise ForeignPreview("The send stop belongs to another intent.")
            return previous, False
        load_preview(
            token,
            salt=SALT,
            link=return_link(caller),
            max_age=CONTROL_PREVIEW_MAX_AGE,
        )
        definition = ScheduleDefinition.objects.get(pk=UUID(value["definition"]))
        revision = UUID(value["revision"])
        mode, cycle = value["mode"], value["cycle"]
        expires = datetime.fromisoformat(value["expires"])
        now = _now()
        # A Testing stop names the campaign's current rehearsal (#531).
        epoch = current_epoch(campaign.pk, mode)
        if FamilySendStop.objects.filter(
            definition_id=definition.pk,
            revision_id=revision,
            mode=mode,
            production_cycle=cycle,
            rehearsal_epoch_id=epoch,
        ).exists():
            raise StaleRecordError(ALREADY_STOPPED)
        current_cycle = campaign.production_cycle if mode == "production" else 0
        if (
            runtime.current_campaign_id != campaign.pk
            or runtime.mode != mode
            or runtime.version != value["runtime_version"]
            or cycle != current_cycle
            or definition.campaign_id != campaign.pk
            or definition.current_revision_id != revision
            or now >= expires
        ):
            raise StaleRecordError(SEND_CHANGED)
        if stop_waits(campaign.pk, mode):
            raise StaleRecordError(STILL_PREPARING)
        counts = count_send(
            campaign.pk, definition.pk, revision, value["kind"], mode, cycle, now
        )
        if not counts.stoppable:
            raise StaleRecordError(SEND_CHANGED)
        impact = _impact(definition.pk, revision, mode, cycle, counts.unplanned)
        stop = FamilySendStop.objects.create(
            id=key,
            campaign_id=campaign.pk,
            definition_id=definition.pk,
            revision_id=revision,
            mode=mode,
            production_cycle=cycle,
            rehearsal_epoch_id=epoch,
            session_id=caller.portal_session.pk,
            authenticated_at=sign_in_instant(caller),
            preview_at=datetime.fromisoformat(value["observed"]),
            expires_at=expires,
            expected_runtime_version=value["runtime_version"],
            impact=impact,
            actor_id=actor.identity,
            correlation_id=current_correlation(),
        )
        record_action(
            Action.FAMILY_SEND_STOPPED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor.identity,
            subject_id=stop.pk,
            context={"outcome": Outcome.SUCCEEDED, "count": impact["skipped"]},
        )
        return stop, True
