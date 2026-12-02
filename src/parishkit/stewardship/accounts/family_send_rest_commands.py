"""Send to the rest (#2546): an Administrator's preview and confirm.

The Mail queue's Family send panel and ``pk-admin send rest-preview`` /
``send rest-confirm`` call these functions with their caller, so both
channels check and record the same way. A stopped send (#531) is never
reopened: the stop is permanent and the database refuses new work of it.
Instead the preview builds the schedule change that moves the stopped
schedule's send time to now, through the Dates and mail schedules page's
own review (``admin_changes.review_change``), and confirm records it as
that page's confirmation does (``admin_editing.confirm_intent``). The
configuration installer then applies it like any schedule edit: a new
revision, which is a new and unstopped send, owed to every Family whose
slot is not fulfilled; the Families the stopped send reached are not
emailed again. See the background-processing spec, "Sending a stopped send
to the rest".
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from django.core import signing
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.family_send_stop import current_epoch
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.send_progress import owed_afresh, read_send
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    CONTROL_PREVIEW_MAX_AGE,
    load_preview,
    return_link,
)

from .admin_editing import confirm_intent, editable_configuration, principal
from .family_send_stop_commands import ForeignPreview
from .request_models import ConfigurationChangeRequest
from .schedule_changes import confirm_scope, preview_salt

SALT = "stewardship-family-send-rest-v1"
# Why there is nothing to send to the rest; each is a stale_version refusal.
NOTHING_TO_SEND = _(
    "There is no stopped Family email send to send to the rest right now."
)
SEND_CHANGED = _(
    "This send changed since you looked (its schedule was changed, the mode "
    "changed or it was already sent to the rest). Review it again."
)
# The preview's lines (the panel draws them and ``pk-admin send
# rest-confirm`` prints them at its prompt).
NOT_AGAIN = _("Families who already got it are not emailed again.")
NO_FAMILY = _("No Family is left to email from this send.")
REMINDERS_FOLLOW = _(
    "Their reminders then go out at their own times, once the invitation reaches them."
)
NOT_KNOWN = _("not known yet")
# The campaign states in which each mode sends Family email, as planning
# reads them (send_progress._SCOPE).
SENDING_STATES = {"testing": {"draft"}, "production": {"scheduled", "active"}}
# The binding's fields.
_FIELDS = {
    "key",
    "actor",
    "campaign",
    "definition",
    "revision",
    "kind",
    "mode",
    "cycle",
    "families",
    "send_at",
    "intent",
}


@dataclass(frozen=True)
class RestPreview:
    """What Send to the rest would do now, and the signed binding.

    ``send_at`` is the new send time. ``families`` is how many Families the
    new send is owed now (None while that cannot be known). ``blocking``
    counts the stopped send's work that blocks the schedule change, and
    ``problems`` the schedule rules' refusals of the new time, in the
    page's words. ``token`` is None when there is nothing to confirm: no
    Family left, blocking work or a problem.
    """

    campaign_id: UUID
    definition_id: UUID
    revision_id: UUID
    kind: str
    mode: str
    due_at: datetime
    stopped_at: datetime
    send_at: datetime
    families: int | None
    blocking: int
    problems: tuple
    paused: bool
    expires_at: datetime
    token: str | None


@dataclass(frozen=True)
class RestRequest:
    """The schedule change Send to the rest recorded (``receipt``, the
    configuration request's status), with what its binding named.
    ``created`` is False for a repeated confirmation."""

    receipt: object
    created: bool
    definition_id: UUID
    revision_id: UUID
    kind: str
    send_at: datetime
    families: int | None


def offer(send, campaign, mode):
    """Whether the panel offers Send to the rest: None, "ready" or "wait".

    Offered while the send ``send`` (a ``SendProgress``) the panel shows is
    stopped and still its schedule's current revision, with no change to it
    being applied (``SendCounts.restartable``), in a ``campaign`` that still
    sends that email in ``mode``. "wait" shows it unavailable, with its
    reason, while emails of the stopped send are still going out or not
    sure they arrived (they would block the schedule change).
    """
    if send is None or campaign is None or not send.counts.restartable:
        return None
    if campaign.state not in SENDING_STATES.get(mode, ()):
        return None
    return "ready" if send.counts.rest_ready else "wait"


def send_time(now, zone, saved):
    """The new send time's civil date and time for a schedule saved as
    ``saved``: ``now`` in the campaign's ``zone``, to the minute.

    The seconds are dropped, so the time is never in the future. When that
    is the schedule's saved date and time already (stopped and sent to the
    rest in the minute it fell due), it is one minute earlier, so the change
    always makes a new revision. Returns ``(date, time)`` as ISO strings.
    """
    local = now.astimezone(ZoneInfo(zone)).replace(second=0, microsecond=0)
    if (local.date().isoformat(), local.time().isoformat()) == (
        saved.get("date"),
        saved.get("time"),
    ):
        local -= timedelta(minutes=1)
    return local.date().isoformat(), local.time().isoformat(timespec="seconds")


def _send(runtime, campaign, now):
    """The stopped send the Family send panel shows, if it can be sent on."""
    mode = runtime.mode
    cycle = campaign.production_cycle if mode == "production" else 0
    counts = read_send(campaign.pk, mode, cycle, now)
    if counts is None or not counts.restartable:
        raise StaleRecordError(NOTHING_TO_SEND)
    if campaign.state not in SENDING_STATES[mode]:
        raise StaleRecordError(NOTHING_TO_SEND)
    return counts


def _problems(error):
    """The page's words for each problem an ``InvalidChange`` lists."""
    return tuple(dict.fromkeys(problem["message"] for problem in error.fields))


def preview(caller, service):
    """Build Send to the rest's review of the panel's stopped send; change
    nothing.

    Who may send it is who may stop a send (``principal``'s ``configure``).
    Refused (``StaleRecordError``) when there is no stopped send to send:
    none shown, its schedule already changed, a change to it still being
    applied, or a campaign that no longer sends that email.
    """
    from parishkit.stewardship.admin_changes import InvalidChange, review_change

    with work_transaction():
        actor = principal(caller, service)
        runtime = editable_configuration(service)
        campaign = runtime.current_campaign
        if campaign is None:
            raise StaleRecordError(NOTHING_TO_SEND)
        now = _now()
        counts = _send(runtime, campaign, now)
        definition = ScheduleDefinition.objects.select_related("current_revision").get(
            pk=counts.definition_id
        )
        saved = definition.current_revision.values
        zone = campaign.active_configuration.values["timezone"]
        day, clock = send_time(now, zone, saved)
        change = {
            "window": {},
            "schedules": [{"id": str(definition.pk), "date": day, "time": clock}],
            "series": [],
            "edits": [],
        }
        try:
            context = review_change(
                service,
                actor,
                campaign.pk,
                change,
                expected_version=runtime.active_configuration.digest,
            )
        except InvalidChange as error:
            context, problems = None, _problems(error)
        else:
            problems = ()
        families = owed_afresh(
            campaign.pk, definition.pk, counts.kind, counts.mode, counts.cycle
        )
        blocking = 0 if context is None else context["blocking"]
        if not counts.rest_ready:
            # Emails of the stopped send still going out or not sure they
            # arrived: the panel shows the button unavailable until they
            # finish, so its preview offers no confirmation either, even
            # where the schedule review alone would admit the change.
            blocking = max(blocking, counts.remaining + counts.uncertain)
        intent = None if context is None else context["preview"]
        send_at = (
            datetime.fromisoformat(f"{day}T{clock}")
            .replace(tzinfo=ZoneInfo(zone))
            .astimezone(now.tzinfo)
        )
        expires = now + timedelta(seconds=CONTROL_PREVIEW_MAX_AGE)
        token = None
        if intent is not None and families != 0 and not blocking:
            token = signing.dumps(
                {
                    "key": str(uuid4()),
                    "actor": str(actor.identity),
                    "campaign": str(campaign.pk),
                    "definition": str(definition.pk),
                    "revision": str(counts.revision_id),
                    "kind": counts.kind,
                    "mode": counts.mode,
                    "cycle": counts.cycle,
                    "families": families,
                    "send_at": send_at.isoformat(),
                    "intent": intent,
                },
                salt=SALT,
            )
        return RestPreview(
            campaign_id=campaign.pk,
            definition_id=definition.pk,
            revision_id=counts.revision_id,
            kind=counts.kind,
            mode=counts.mode,
            due_at=definition.current_revision.due_at,
            stopped_at=counts.stopped_at,
            send_at=send_at,
            families=families,
            blocking=blocking,
            problems=problems,
            paused=counts.mode == "production" and campaign.delivery_paused,
            expires_at=expires,
            token=token,
        )


def binding(token):
    """The signed binding of a preview token, checked for shape only.

    No lifetime here, so an exact replay still finds its request;
    ``confirm`` checks the five minutes for a new one. Tampered or foreign
    tokens raise ``BadSignature``; a malformed one ``ValueError``.
    """
    if type(token) is not str or len(token) > 300_000:
        raise ValueError("Invalid send to the rest preview.")
    value = signing.loads(token, salt=SALT)
    if (
        type(value) is not dict
        or set(value) != _FIELDS
        or type(value["intent"]) is not str
        or type(value["cycle"]) is not int
        # Only None (not known yet) or a positive count is ever signed.
        or not (
            value["families"] is None
            or (type(value["families"]) is int and value["families"] > 0)
        )
        or value["kind"] not in {"initial", "reminder"}
        or value["mode"] not in {"testing", "production"}
    ):
        raise ValueError("Invalid send to the rest preview.")
    return value


def _recheck(service, value, campaign_id):
    """Refuse a confirmation whose send changed since its preview.

    Runs in the request's own transaction, under the work lock
    ``confirm_intent`` holds: the campaign and mode are unchanged, the
    schedule's current revision is still the stopped one and its stop is
    still in force.
    """
    runtime = editable_configuration(service)
    mode, cycle = value["mode"], value["cycle"]
    campaign = runtime.current_campaign
    definition = ScheduleDefinition.objects.filter(pk=value["definition"]).first()
    if (
        campaign is None
        or campaign.pk != campaign_id
        or runtime.mode != mode
        or cycle != (campaign.production_cycle if mode == "production" else 0)
        or campaign.state not in SENDING_STATES[mode]
        or definition is None
        or str(definition.current_revision_id) != value["revision"]
        or not FamilySendStop.objects.filter(
            definition_id=definition.pk,
            revision_id=definition.current_revision_id,
            mode=mode,
            production_cycle=cycle,
            rehearsal_epoch_id=current_epoch(campaign.pk, mode),
        ).exists()
    ):
        raise StaleRecordError(SEND_CHANGED)


def _pending(definition_id, request_id):
    """Whether a configuration request other than ``request_id`` naming the
    schedule ``definition_id`` is still unfinished."""
    finished = ("applied", "failed", "cancelled")
    return (
        ConfigurationChangeRequest.objects.filter(
            patch__contains=[{"section": "schedules", "id": str(definition_id)}]
        )
        .exclude(pk=request_id)
        .exclude(checkpoints__state__in=finished)
        .exists()
    )


def confirm(caller, service, *, token, record=None):
    """Record the schedule change the preview names; return a RestRequest.

    The change is recorded as the Dates and mail schedules page's
    confirmation records one (``confirm_intent``), which rechecks the
    Administrator, the applied configuration and the campaign's work under
    the work lock. In the request's own transaction this also rechecks the
    send (``_recheck``) and records ``family_send_rest_requested``; then
    ``record(request)``, when given, records the command's own event (``pk-admin
    send rest-confirm``). An exact replay of the same preview returns the
    request it made (``created`` False). Refused with ``StaleRecordError``
    when the preview expired or the send changed, ``ForeignPreview`` when
    the preview is another Administrator's.
    """
    value = binding(token)
    actor = principal(caller, service)
    if value["actor"] != str(actor.identity):
        raise ForeignPreview("The send to the rest preview belongs to another scope.")
    campaign_id = UUID(value["campaign"])
    salt = preview_salt(campaign_id)
    intent_key = UUID(signing.loads(value["intent"], salt=salt)["key"])
    existing = ConfigurationChangeRequest.objects.filter(
        actor_id=actor.identity, request_key=intent_key
    ).exists()
    if not existing:
        # A new confirmation must be within the preview's five minutes; an
        # exact replay of a recorded one returns its request whatever its age.
        load_preview(
            token,
            salt=SALT,
            link=return_link(caller),
            max_age=CONTROL_PREVIEW_MAX_AGE,
        )
    created = []

    def attach(request, extra):
        """Recheck the send and record the event, in the request's
        transaction."""
        _recheck(service, value, campaign_id)
        if _pending(value["definition"], request.pk):
            raise StaleRecordError(SEND_CHANGED)
        context = {"outcome": Outcome.SUCCEEDED}
        if value["families"] is not None:
            context["count"] = value["families"]
        record_action(
            Action.FAMILY_SEND_REST_REQUESTED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor.identity,
            subject_id=request.pk,
            context=context,
        )
        if record is not None:
            record(request)
        created.append(request.pk)

    receipt = confirm_intent(
        caller,
        service,
        actor,
        token=value["intent"],
        salt=salt,
        link=return_link(caller),
        current_scope=lambda service: confirm_scope(service, campaign_id),
        attach=attach,
    )
    return RestRequest(
        receipt=receipt,
        created=bool(created),
        definition_id=UUID(value["definition"]),
        revision_id=UUID(value["revision"]),
        kind=value["kind"],
        send_at=datetime.fromisoformat(value["send_at"]),
        families=value["families"],
    )
