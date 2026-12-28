"""Send to the rest (#2546): an Administrator's preview and confirm.

The Mail queue's offer line below its Family send panel (in a browser or
through ``pk-admin post mail_queue``) calls these functions with its
caller. They act on the stopped send the offer line names
(``jobs.send_rest_offer.read_offer``), whatever send the panel shows; the
preview names
it and its signed binding names its revision. A stopped send
(#531) is never reopened: the stop is permanent and the database refuses
new work of it. Instead the preview builds the schedule change that gives
the stopped schedule a new send time that has passed (a reminder's now, an
invitation's one minute before its own, so it stays before every reminder,
#2563), through the Dates and mail schedules page's own review
(``admin_changes.review_change``), and confirm records it as that page's
confirmation does (``admin_editing.confirm_intent``,
privileged, so the command line is fresh-gated). The configuration
installer then applies it like any schedule edit: a new revision, which is
a new and unstopped send, owed to every Family whose slot is not fulfilled;
the Families the stopped send reached are not emailed again. See the
background-processing spec, "Sending a stopped send to the rest", and the
admin-portal spec, "Send to the rest", for the words.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.core import signing
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.family_send_stop import current_epoch
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.send_progress import count_send, owed_afresh
from parishkit.stewardship.jobs.send_rest_offer import (
    REST_EVENT,
    SENDING_STATES,
    instant,
    read_offer,
    send_time,
)
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    CONTROL_PREVIEW_MAX_AGE,
    load_preview,
    return_link,
)

from .actor_names import actor_names, actor_of
from .admin_editing import confirm_intent, editable_configuration, principal
from .family_send_stop_commands import ForeignPreview
from .request_models import ConfigurationChangeRequest, ConfigurationRequestCheckpoint
from .runtime_models import SystemConfiguration
from .schedule_changes import confirm_scope, preview_salt

__all__ = ["SENDING_STATES", "send_time"]

SALT = "stewardship-family-send-rest-v1"
# Why there is nothing to send to the rest; each is a stale_version refusal.
NOTHING_TO_SEND = _(
    "There is no stopped Family email send to send to the rest right now."
)
SEND_CHANGED = _(
    "This send changed since you looked (its schedule was changed, the mode "
    "changed, a Testing rehearsal ended or it was already sent to the rest). "
    "Review it again."
)
ALREADY_APPLYING = _("Send to the rest is already being applied for this send.")
NOT_DUE = _("This send's time has not come yet, so it can't be sent to the rest.")
NOT_SETTLED = _(
    "Emails of this send are still going out or not sure they arrived. "
    "Review it again once they are settled."
)
# Another unfinished change names the schedule. A Pages and emails change
# to the email it sends keeps the send stopped once applied, and Send to
# the rest then sends the new text (#2553; background-processing spec,
# "Keeping a stop across an email change"); any other is worded
# neutrally, since it may move or remove the schedule.
CHANGE_WAITING = _(
    "A change to this email is waiting to be applied. The send stays "
    "stopped; Send to the rest then sends the new text."
)
SCHEDULE_CHANGE_WAITING = _(
    "A change to this send's schedule is waiting to be applied."
)
# The preview's lines, which the panel draws.
NOT_AGAIN = _("Families who already got it are not emailed again.")
NO_FAMILY = _("No Family is left to email.")
# For an invitation: the Families it reaches skip the reminders already
# sent (#2563; background-processing spec, "Reminders already sent").
REMINDERS_SKIPPED = _(
    "Reminders already sent are skipped for these Families. They get only the "
    "reminders still to come, after the invitation."
)
# For a reminder: a Family whose invitation came after the stopped
# reminder's time skips it, and is not in the count.
REMINDER_LATE = _(
    "Families whose invitation reached them after this reminder's time skip it."
)
# Nor is one that a later reminder reached, or may have (#4145).
REMINDER_OVERTAKEN = _("So do Families that a later reminder has reached, or may have.")
NOT_KNOWN = _("not known yet")
# A sample's link addresses, removed so nothing is followed from the page.
_HREF = re.compile(r'\s+href="[^"]*"')
# A sample Family's address: never a real one (the reserved .invalid domain).
SAMPLE_ADDRESS = "sample.family@example.invalid"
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

    The send is ``revision_id`` of ``definition_id`` (``kind``, ``mode``),
    due at ``due_at`` and stopped at ``stopped_at`` by ``stopped_by`` (an
    ``Actor``); ``sent`` Families got it. ``send_at`` is the new send time.
    ``families`` is how many Families the new send is owed now (None while
    that cannot be known), ``failed`` how many of them had their email of
    the stopped send fail. ``reason`` says why there is nothing to confirm
    (None, ``changing``, ``notdue``, ``sending``, ``unknown``, ``nobody`` or
    ``rule``): ``blocking`` counts the stopped send's work that blocks the
    change (``sending`` of it still going out, ``unknown`` not sure it
    arrived), ``problems`` the schedule rules' refusals in the page's
    words, ``request_id`` the waiting change and ``changes_email`` whether
    it changes the email's text; ``notdue`` is a stopped revision whose
    ``due_at`` is still to come. ``leaves_series`` is a reminder leaving
    its series; ``content_at`` and ``content_by`` when and by whom
    the email's text last changed (None when not known); ``sample`` the See
    the email sample (``{"subject", "html"}``, or None). ``paused`` is
    whether Pause and resume mail holds the current campaign's mail now, in
    Testing or Production, so the new emails wait for Resume. ``token`` is
    None when there is nothing to confirm.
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
    stopped_by: object = None
    sent: int = 0
    failed: int = 0
    reason: str | None = None
    sending: int = 0
    unknown: int = 0
    request_id: UUID | None = None
    changes_email: bool = False
    leaves_series: bool = False
    content_at: datetime | None = None
    content_by: object = None
    sample: dict | None = None

    @property
    def skipped(self):
        """The Families who get it other than those whose email failed."""
        return None if self.families is None else self.families - self.failed


@dataclass(frozen=True)
class RestRequest:
    """The schedule change Send to the rest recorded (``receipt``, the
    configuration request's status), with what its binding named.
    ``created`` is False for a repeated confirmation. ``families`` is the
    count the confirmation recounted under the work lock (its event's);
    ``paused`` whether mail was paused then, in either mode."""

    receipt: object
    created: bool
    definition_id: UUID
    revision_id: UUID
    kind: str
    send_at: datetime
    families: int | None
    paused: bool = False


def _stopped(runtime, campaign, now):
    """The stopped send the offer line names, read in full.

    The offer's own choice (``read_offer``), so the preview names the
    send the line names. Refused
    (``StaleRecordError``) with no current campaign or no stopped send
    left to send, and while its own Send to the rest is being applied. A
    revision not yet due is previewed with nothing to confirm (``notdue``),
    and refused at confirmation, so a reminder is never sent early.
    """
    if campaign is None:
        raise StaleRecordError(NOTHING_TO_SEND)
    mode = runtime.mode
    cycle = campaign.production_cycle if mode == "production" else 0
    offer = read_offer(campaign, mode, cycle, now, full=True)
    if offer is None:
        raise StaleRecordError(NOTHING_TO_SEND)
    if offer.state == "pending":
        raise StaleRecordError(ALREADY_APPLYING)
    return offer


def _problems(error):
    """The page's words for each problem an ``InvalidChange`` lists."""
    return tuple(dict.fromkeys(problem["message"] for problem in error.fields))


def _reason(offer, context, problems):
    """Why the preview has nothing to confirm, or None: the offer line's
    own state first (another change waits, not due yet, still going out,
    not sure they arrived, nobody left, an invitation in the campaign's
    first minute), then what the schedule review adds (work the panel does
    not count, such as running preparation; any rule it refuses, ``rule``
    too)."""
    if offer.state != "ready":
        return offer.state
    if context is not None and context["blocking"]:
        return "sending"
    if problems or context is None or context["preview"] is None:
        return "rule"
    return None


def _leaves_series(runtime, campaign, offer, day):
    """Whether a reminder moved to ``day`` leaves its remembered series:
    the series holds it and its rule does not give that date, the test
    ``series_schema.upkeep`` takes it out by (#1521)."""
    from parishkit.stewardship.campaigns.recurrence import expand

    from .series_schema import SECTION

    if offer.kind != "reminder":
        return False
    sections = runtime.active_configuration.canonical_document["sections"]
    for row in sections.get(SECTION, []):
        values = row["values"]
        if (
            values["campaign_id"] == str(campaign.pk)
            and str(offer.definition_id) in values["schedules"]
        ):
            return day not in expand(values["rule"]).get("dates", ())
    return False


def content_change(template_id):
    """When the email ``template_id``'s current text was applied, and by
    whom: ``(applied_at, actor_id)`` of the applied configuration request
    that added that email record, or None when there is none to name (the
    campaign's first content, or an operator's recovery)."""
    if not template_id:
        return None
    row = (
        ConfigurationRequestCheckpoint.objects.filter(
            state="applied",
            request__actor_id__isnull=False,
            request__patch__contains=[
                {"operation": "add", "section": "content", "id": str(template_id)}
            ],
        )
        .order_by("-created_at")
        .values_list("created_at", "request__actor_id")
        .first()
    )
    return row


def sample_email(runtime, campaign, offer):
    """The See the email sample, or None: ``{"subject", "html", "counts_now"}``
    (the last whether it shows the count of Families responded now, #3261).

    One email of the new send, compiled by the real send's own renderer
    (``render_family_mail``) from the applied email the schedule sends,
    with the campaign banner and, in Testing, the TEST banner routed to the
    Testing recipient. Every Family value is a made-up sample
    (``content_forms.SAMPLE_FAMILY``): no real Family's name, code or link.
    Its link addresses are removed, so nothing is followed from the page.
    None when the email cannot be compiled now (no such email applied, or
    Testing without a Testing recipient), which the send would refuse too.
    """
    from parishkit.stewardship.jobs.campaign_mail_values import (
        campaign_values,
        document_parish,
    )
    from parishkit.stewardship.jobs.family_mail_content import (
        CODE_PLACEHOLDER,
        LINK_PLACEHOLDER,
        PRIVATE_NAMES,
        FamilyMailTemplate,
        render_family_mail,
    )
    from parishkit.stewardship.jobs.outbox_validation import DeliveryIdentity
    from parishkit.stewardship.web.content import FAMILY_NAME_PLACEHOLDERS, email_banner

    from .branding_context import banner_for_email
    from .configuration_models import AppliedIntegration
    from .content_forms import (
        SAMPLE_FAMILY,
        counts_now,
        sample_generic_family_url,
        sample_responded,
    )
    from .content_models import ContentVersion
    from .hosted_file_content import links_for
    from .hosted_files import public_origin

    version = runtime.active_configuration
    template = ContentVersion.objects.filter(
        configuration=version,
        campaign_id=campaign.pk,
        kind="email",
        record_id=offer.template_id,
    ).first()
    email = AppliedIntegration.objects.filter(
        configuration=version, kind="email"
    ).first()
    testing = offer.mode == "testing"
    if template is None or email is None:
        return None
    # An email integration without a sender or reply-to: no sample. Read
    # here, outside the ``try``, so a KeyError from the renderer itself is
    # a bug that surfaces rather than a missing sample.
    sender = email.settings.get("sender")
    reply_to = email.settings.get("reply_to")
    if not sender or not reply_to:
        return None
    values = campaign.active_configuration.values
    origin = public_origin()
    content = {
        "campaign_id": campaign.pk,
        "subject": template.subject,
        "html": template.html,
        "text": template.text,
    }
    try:
        render = render_family_mail(
            identity=DeliveryIdentity(
                scope_id=campaign.pk,
                campaign_id=campaign.pk,
                semantic_key=uuid4(),
                family_id=uuid4(),
                mode=offer.mode,
                routing="testing_override" if testing else "production",
                purpose=offer.kind,
                credential_namespace="production",
                rehearsal_epoch_id=uuid4() if testing else None,
            ),
            configuration_id=version.pk,
            template_id=template.pk,
            template=FamilyMailTemplate(template.subject, template.html, template.text),
            values=campaign_values(
                parish=document_parish(version.canonical_document), campaign=values
            )
            | {
                name: value
                for name, value in SAMPLE_FAMILY.items()
                if name in FAMILY_NAME_PLACEHOLDERS and name not in PRIVATE_NAMES
            }
            | {
                # This site's own sign-in address, as every sample shows it
                # (#3227 D20).
                "generic_family_url": sample_generic_family_url(),
                "pronoun": "We",
                # The count now; the new send takes its own when it starts.
                "families_responded": sample_responded(content),
            },
            sender=sender,
            reply_to=reply_to,
            intended_recipients=(SAMPLE_ADDRESS,),
            testing_recipient=runtime.testing_recipient if testing else None,
            banner=email_banner(
                banner_for_email(values, template.slot, origin=origin), values["name"]
            ),
            files=links_for(origin, template.html, template.text),
        )
    except ValueError:
        # An email the renderer refuses: the sample is left out, never a
        # 500.
        return None
    # The redacted code and link slots get the sample's made-up values.
    html = render.html.replace(CODE_PLACEHOLDER, SAMPLE_FAMILY["family_code"])
    html = html.replace(LINK_PLACEHOLDER, SAMPLE_FAMILY["family_url"])
    # The markup is sanitized content plus server-built banners, so safe to
    # draw; only its link addresses are dropped.
    return {
        "subject": render.subject,
        "html": mark_safe(_HREF.sub("", html)),
        "counts_now": counts_now(content),
    }


def preview(caller, service):
    """Build Send to the rest's review of the offer line's stopped send;
    change nothing.

    Who may send it is who may stop a send (``principal``'s ``configure``).
    Refused (``StaleRecordError``) when there is no stopped send to send
    (``_stopped``). A preview with nothing to confirm says why
    (``RestPreview.reason``) and carries no token.
    """
    from parishkit.stewardship.admin_changes import InvalidChange, review_change

    with work_transaction():
        actor = principal(caller, service)
        runtime = editable_configuration(service)
        campaign = runtime.current_campaign
        now = _now()
        offer = _stopped(runtime, campaign, now)
        zone = campaign.active_configuration.values["timezone"]
        day, clock = send_time(now, zone, offer.values, offer.kind, offer.due_at)
        change = {
            "window": {},
            "schedules": [{"id": str(offer.definition_id), "date": day, "time": clock}],
            "series": [],
        }
        context, problems = None, ()
        try:
            # Another change still waiting is reason enough, as is a send
            # not due yet: the review would read the configuration that
            # change has yet to replace, or move a send not yet due.
            if offer.state not in ("changing", "notdue"):
                context = review_change(
                    service,
                    actor,
                    campaign.pk,
                    change,
                    expected_version=runtime.active_configuration.digest,
                )
        except InvalidChange as error:
            problems = _problems(error)
        reason = _reason(offer, context, problems)
        counts = offer.counts
        blocking = counts.remaining + counts.uncertain
        if context is not None:
            blocking = max(blocking, context["blocking"])
        families = offer.families
        # Who got the stopped send, and whose email of it failed, is the
        # revision first stopped: a stop carried across a change to its
        # email (#2553) names a revision nothing was sent from.
        first = counts
        if offer.stopped_revision not in (None, offer.revision_id):
            first = count_send(
                campaign.pk,
                offer.definition_id,
                offer.stopped_revision,
                offer.kind,
                offer.mode,
                offer.cycle,
                now,
            )
        failed = 0
        if families and first.failed:
            failed = owed_afresh(
                campaign.pk,
                offer.definition_id,
                offer.kind,
                offer.mode,
                offer.cycle,
                failed_of=offer.stopped_revision or offer.revision_id,
            )
        send_at = instant(day, clock, zone, now)
        token = None
        if reason is None:
            token = signing.dumps(
                {
                    "key": str(uuid4()),
                    "actor": str(actor.identity),
                    "campaign": str(campaign.pk),
                    "definition": str(offer.definition_id),
                    "revision": str(offer.revision_id),
                    "kind": offer.kind,
                    "mode": offer.mode,
                    "cycle": offer.cycle,
                    "families": families,
                    "send_at": send_at.isoformat(),
                    "intent": context["preview"],
                },
                salt=SALT,
            )
        changed = content_change(offer.template_id)
        names = actor_names([offer.stopped_by, changed[1] if changed else None])
        return RestPreview(
            campaign_id=campaign.pk,
            definition_id=offer.definition_id,
            revision_id=offer.revision_id,
            kind=offer.kind,
            mode=offer.mode,
            due_at=offer.due_at,
            stopped_at=offer.stopped_at,
            stopped_by=actor_of(names, offer.stopped_by),
            send_at=send_at,
            sent=first.sent,
            families=families,
            failed=failed or 0,
            blocking=blocking if reason in ("sending", "unknown") else 0,
            reason=reason,
            sending=max(counts.remaining, blocking - counts.uncertain),
            unknown=counts.uncertain,
            request_id=offer.request_id,
            changes_email=offer.changes_email,
            problems=problems,
            leaves_series=_leaves_series(runtime, campaign, offer, day),
            # Pause and resume mail holds the current mode's mail, in
            # Testing as in Production (#2555), and this send is always the
            # current mode's (a changed mode is refused at confirmation), so
            # the campaign's pause, the one ``leader_email_views.mail_paused``
            # reads, holds its emails in either mode (#2558).
            paused=campaign.delivery_paused,
            content_at=changed[0] if changed else None,
            content_by=actor_of(names, changed[1]) if changed else None,
            sample=sample_email(runtime, campaign, offer),
            expires_at=now + timedelta(seconds=CONTROL_PREVIEW_MAX_AGE),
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


def _recheck(service, value, campaign_id, request_id):
    """Refuse a confirmation whose send changed since its preview; return
    the Families the new send would be owed now.

    Runs in the request's own transaction, under the work lock
    ``confirm_intent`` holds: the campaign and mode are unchanged, the
    schedule's current revision is still the stopped one and due, its stop
    is still in force, none of its emails is still going out or not sure it
    arrived, and no other unfinished request names the schedule
    (``_pending``). The Families are then recounted with the preview's own
    rules, so the recorded count is the one this moment holds; none left is
    refused.
    """
    runtime = editable_configuration(service)
    mode, cycle = value["mode"], value["cycle"]
    campaign = runtime.current_campaign
    definition = (
        ScheduleDefinition.objects.select_related("current_revision")
        .filter(pk=value["definition"])
        .first()
    )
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
    now = _now()
    if definition.current_revision.due_at > now:
        raise StaleRecordError(NOT_DUE)
    # An email of the stopped send still going out or not sure it arrived
    # since the preview: the schedule change would be refused underneath.
    counts = count_send(
        campaign.pk,
        definition.pk,
        definition.current_revision_id,
        value["kind"],
        mode,
        cycle,
        now,
    )
    if counts.remaining or counts.uncertain:
        raise StaleRecordError(NOT_SETTLED)
    pending = _pending(definition.pk, request_id)
    if pending is not None:
        raise StaleRecordError(
            {
                "rest": SEND_CHANGED,
                "email": CHANGE_WAITING,
                "schedule": SCHEDULE_CHANGE_WAITING,
            }[pending]
        )
    families = owed_afresh(campaign.pk, definition.pk, value["kind"], mode, cycle)
    if families == 0:
        raise StaleRecordError(NO_FAMILY)
    return families, campaign


def _pending(definition_id, request_id):
    """Another unfinished configuration request naming the schedule
    ``definition_id``: None when there is none, else what it is, in the
    offer's order: ``rest`` (a Send to the rest's), ``email`` (a change
    to an email's text on Pages and emails, which switches the schedule)
    or ``schedule`` (any other change naming it)."""
    finished = ("applied", "failed", "cancelled")
    found = dict(
        ConfigurationChangeRequest.objects.filter(
            patch__contains=[{"section": "schedules", "id": str(definition_id)}]
        )
        .exclude(pk=request_id)
        .exclude(checkpoints__state__in=finished)
        .values_list("pk", "patch")
    )
    if not found:
        return None
    if AuditEvent.objects.filter(event_type=REST_EVENT, subject_id__in=found).exists():
        return "rest"
    if any(
        change.get("section") == "content"
        for patch in found.values()
        for change in patch
    ):
        return "email"
    return "schedule"


def _recorded_count(request_id):
    """The Families a recorded Send to the rest counted (its event's
    ``count``), or None while not known."""
    event = (
        AuditEvent.objects.filter(event_type=REST_EVENT, subject_id=request_id)
        .select_related("auditcontext")
        .first()
    )
    if event is None:
        return None
    return event.auditcontext.context.get("count")


def confirm(caller, service, *, token):
    """Record the schedule change the preview names; return a RestRequest.

    The change is recorded as the Dates and mail schedules page's
    confirmation records one (``confirm_intent``, privileged), which
    rechecks the Administrator, holds a command-line session ``FOR SHARE``
    (recording ``automation_fresh_gate`` once), and rechecks the applied
    configuration and the campaign's work under the work lock. In the
    request's own transaction this also rechecks the send and recounts its
    Families (``_recheck``) and records ``family_send_rest_requested`` with
    that count. An exact replay of the same
    preview returns the request it made (``created`` False) with the count
    its event recorded. Refused with ``StaleRecordError`` when the preview
    expired, the send changed, another change waits or no Family is left,
    ``ForeignPreview`` when the preview is another Administrator's.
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
        """Recheck the send, recount it and record the event, in the
        request's transaction."""
        families, campaign = _recheck(service, value, campaign_id, request.pk)
        context = {"outcome": Outcome.SUCCEEDED}
        if families is not None:
            context["count"] = families
        record_action(
            Action.FAMILY_SEND_REST_REQUESTED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor.identity,
            subject_id=request.pk,
            context=context,
        )
        # Either mode's pause, read under the work lock (#2558).
        created.append((families, campaign.delivery_paused))

    receipt = confirm_intent(
        caller,
        service,
        actor,
        token=value["intent"],
        salt=salt,
        link=return_link(caller),
        current_scope=lambda service: confirm_scope(service, campaign_id),
        attach=attach,
        # Fresh-gated, as the command's catalog declares: a command-line
        # session is held FOR SHARE under the work lock and
        # automation_fresh_gate recorded; a repeat is checked again but
        # records none (as Stop this send's confirm, sign_in_instant).
        privileged=True,
    )
    if created:
        families, paused = created[0]
    else:
        # A repeat (a double submit or a resubmit) records nothing, so it
        # reads the pause now, as ``leader_email_views.mail_paused`` does, for
        # the binding's campaign while it is still current (#2558).
        families = _recorded_count(receipt.request_id)
        paused = SystemConfiguration.objects.filter(
            current_campaign_id=campaign_id, current_campaign__delivery_paused=True
        ).exists()
    return RestRequest(
        receipt=receipt,
        created=bool(created),
        definition_id=UUID(value["definition"]),
        revision_id=UUID(value["revision"]),
        kind=value["kind"],
        send_at=datetime.fromisoformat(value["send_at"]),
        families=families,
        paused=paused,
    )
