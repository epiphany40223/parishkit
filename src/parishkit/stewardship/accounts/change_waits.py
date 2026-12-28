"""Why a confirmed configuration change is not applied yet (#4055, #4103).

A change that replaces a mail schedule (a new text for an email it sends, a
new date or time, the campaign's dates, a report email's settings) waits in
the configuration installer while an email of that schedule is still being
sent or is Not sure it arrived (``campaigns.admission``). The installer only
tries again, so Change status reads the reason here.

It is the installer's own rule (``admission.schedules_in_flight``), on the same
candidate, for the change the installer would take next.

A change made behind that one, from the same settings, is told so, at its
review and on its own page: once the first is applied, the installer refuses
the second as made from old settings, whatever either changes. Two changes made
in quick succession are not told: the first is applied within seconds. An
earlier change counts as waiting when an email holds it now, or when it was
recorded ``WAITING_SECONDS`` ago and is still not applied, whatever the reason.
The second test can't come and go: a change only gets older.

An action that lets held email go, sends a failed one again, or has a report or an
email made now asks ``mail_change`` first (#4111, #4122, #4129): it would overtake a
change that the installer has not applied yet. ``not_applied`` names the changes
that never will be, so that nobody takes the text in use for the corrected one.

The web login only reads: the queue, the configuration, the schedules' counts
(``stewardship_schedule_work_summary``), and the ids, modes and states of the
emails. It never runs the whole admission check, which may read what only the
installer's login may. The reason is optional: a failed read is logged, and
the page keeps its usual words.
"""

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.db import DatabaseError, connection, transaction
from django.db.models import Max, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils.translation import gettext as _

from parishkit.config import ConfigError
from parishkit.stewardship.observability import Event, emit_failure

# The states of a change the installer has not finished with.
UNFINISHED = frozenset({"staged", "validating", "prepared", "yaml_activated"})
# The sections whose changes can replace a mail schedule.
SECTIONS = frozenset({"campaigns", "schedules"})
# An unfinished change this old waits, for whatever reason. The installer looks
# every two seconds, and after half a minute the first change's own dialog says
# "not applied yet" too (ui-v1.js CONFIRM_WAIT_MS).
WAITING_SECONDS = 30
# How long a change that nothing holds any more may hold back email (#4111). The
# installer applies it within about a minute, and fails one that the database
# keeps refusing after 15 (``configuration_installation.REFUSED_SECONDS``), also
# one that an older release left half applied (#4098); so one older than this is
# stuck, such as behind a stopped installer, and may stay so.
OVERDUE_SECONDS = 20 * 60
# The campaign's fields that move its email (``schedule_window_changed``).
_DATES = frozenset({"timezone", "start_date", "end_date"})
# The Google Workspace settings that an email takes when it is sent.
_SENDER = frozenset({"sender", "reply_to", "delegated_email"})
# The emails that a mail schedule sends: only these can hold a change of it.
_SCHEDULED = ("initial", "reminder", "daily_digest", "weekly_digest", "admin_report")
# The answers that settle an email Not sure it arrived, and so let a change go.
_SETTLES = ("accept", "confirm_unsent", "resend")

# The emails of these schedules' current revisions whose result is unknown: a
# Family email is its occurrence's own, a report email one per recipient.
_UNSETTLED = (
    "SELECT m.id, m.mode FROM stewardship_outbox_message m "
    "WHERE m.state='delivery_unknown' AND (EXISTS ("
    "SELECT 1 FROM stewardship_schedule_occurrence o "
    "JOIN stewardship_schedule_definition d ON d.id=o.definition_id "
    "AND d.current_revision_id=o.revision_id "
    "WHERE o.outbox_id=m.id AND d.id=ANY(%(held)s)) OR EXISTS ("
    "SELECT 1 FROM stewardship_report_email_recipient r "
    "JOIN stewardship_report_email_snapshot s ON s.id=r.snapshot_id "
    "JOIN stewardship_report_email_preparation p ON p.id=s.preparation_id "
    "JOIN stewardship_schedule_definition d ON d.id=p.definition_id "
    "AND d.current_revision_id=p.revision_id "
    "WHERE r.outbox_id=m.id AND d.id=ANY(%(held)s))) "
    "ORDER BY m.mode, m.id"
)


@dataclass(frozen=True)
class EarlierChange:
    """A change recorded before another one, as the other one's reader sees it.

    ``author`` is who made it (an ``actor_names.Actor``), None for the reader's
    own; ``url`` is its status, "" when this reader may not see it.
    """

    made_at: datetime
    author: object = None
    url: str = ""


@dataclass(frozen=True)
class MailWait:
    """What a change waits for: emails, or an earlier change.

    ``unsettled`` counts the emails Not sure it arrived, which a person settles
    at ``url``; 0 while some are only still being sent, which ends by itself.
    ``pausable`` says that pausing mail would end it sooner. ``earlier`` is for
    a change behind another: that ``EarlierChange``, which the emails hold.
    ``known`` is False when it waits for something that can't be named.
    ``overdue`` (``mail_change`` alone): it should have been applied by now;
    ``request_id`` is then the change's, for an action that binds which change its
    reviewer was warned of.
    ``outgoing`` (a change behind another alone): live mail is not paused, so an
    email that the change behind corrects can still go out as it is (#4122).
    """

    unsettled: int = 0
    url: str = ""
    pausable: bool = False
    earlier: EarlierChange | None = None
    known: bool = True
    overdue: bool = False
    request_id: object = None
    outgoing: bool = False


def mail_wait(status, reader_id):
    """The ``MailWait`` that holds the change ``status`` names now, or None.

    ``status`` is the ``RequestStatus`` Change status shows ``reader_id``. None
    too for a change that waits for any other reason, or when the reason could
    not be read: in a savepoint, so the page's later reads still work.
    """
    if status.state not in UNFINISHED:
        return None
    return _optional(_mail_wait, status, reader_id)


def waiting_change(reader_id):
    """The ``MailWait`` of the change that one reviewed now would be behind.

    None when nothing waits, or when it could not be read. Its ``earlier``
    names the waiting change for ``reader_id``.
    """
    return _optional(_waiting_change, reader_id)


def applied_instead(status, reader_id):
    """The ``EarlierChange`` that made ``status``'s change fail, or None.

    A change fails as made from old settings (``stale_base``) when another one,
    made earlier from the same settings, was applied before it. A live end date
    is also refused so when only the campaign moved: then there is none.
    """
    if status.state != "failed" or status.failure_code != "stale_base":
        return None
    return _optional(_applied_instead, status, reader_id)


def follows_another(status):
    """Whether a change was recorded earlier from the same settings as this one.

    The answer never changes, so Change status can keep the room of the longer
    reason from the start, for such a change alone. A finished change needs no
    room, so nothing is read for one.
    """
    if status.state not in UNFINISHED:
        return False
    return bool(_optional(_follows_another, status))


def changes_mail(patch):
    """Whether a change's ``patch`` changes the campaign's email: a schedule (its
    date, its text, a report's settings), an email's text, the dates, or the
    From, Reply-to or sending mailbox's address."""
    return any(_changes_mail(item) for item in patch)


def _changes_mail(item):
    """``changes_mail`` for one item of a patch."""
    values = item.get("values") or {}
    return bool(
        item["section"] == "schedules"
        or (item["section"] == "content" and values.get("kind") == "email")
        or (item["section"] == "campaigns" and _DATES & values.keys())
        or (
            item["section"] == "integrations"
            and _SENDER & (values.get("settings") or {}).keys()
        )
    )


def mail_change(campaign, reader_id=None):
    """The ``MailWait`` of a confirmed change to ``campaign``'s email that is not
    applied yet, or None (#4111).

    Email let go now would go out without it. The caller holds the work order,
    under which a change is recorded and applied, so the answer stays true until
    it commits. ``overdue`` says that nothing holds the change and that it still
    was not applied for ``OVERDUE_SECONDS``: it may never be, so it holds nothing
    back any more, but the reader should know. A change made from settings that
    are no longer current is never applied, and is passed over. ``earlier``
    names the change for ``reader_id``, when given.

    Unlike the reasons on Change status, a failed read is let out: an action
    never goes ahead because the queue could not be read.
    """
    from .request_models import ConfigurationChangeRequest
    from .runtime_models import SystemConfiguration

    runtime = SystemConfiguration.objects.first()
    if runtime is None:
        return None
    queue = list(_queue(runtime))
    requests = ConfigurationChangeRequest.objects.in_bulk(queue)
    waiting = [requests[pk] for pk in queue if changes_mail(requests[pk].patch)]
    if not waiting:
        return None
    change = waiting[0]
    wait = _optional(_held, change, runtime) if change.pk == queue[0] else None
    if wait is None:
        wait = MailWait(known=False, overdue=_overdue(change, campaign))
    wait = replace(wait, request_id=change.pk)
    if reader_id is None:
        return wait
    return replace(wait, earlier=_named(change, reader_id))


def not_applied(campaign, reader_id):
    """The changes to ``campaign``'s email that ended Not applied since mail was
    paused, as ``EarlierChange``s for ``reader_id``, oldest first (#4122).

    Such as the second of two corrections made from the same settings: the first
    is applied, and mail let go now has its text. One that the installer is yet to
    refuse for that is named too. One that somebody made again since is not: a
    later change sets the same fields. That one was applied, or still waits
    (``mail_change``), or is itself named here. Nor is one of schedules that were
    removed since. It only informs, so a failed read names none.
    """
    return _optional(_not_applied, campaign, reader_id) or []


def _not_applied(campaign, reader_id):
    """``not_applied``, letting a failed read out."""
    from parishkit.stewardship.campaigns.delivery_control_models import (
        DeliveryControlCommand,
    )

    from .request_models import (
        ConfigurationChangeRequest,
        ConfigurationRequestCheckpoint,
    )
    from .runtime_models import SystemConfiguration

    # Not ``paused_at``, which is on the campaign's own clock in a rehearsal.
    paused = DeliveryControlCommand.objects.filter(
        campaign_id=campaign.pk, action="pause"
    ).aggregate(at=Max("created_at"))["at"]
    if paused is None:
        return []
    active = SystemConfiguration.objects.get().active_configuration_id
    latest = ConfigurationRequestCheckpoint.objects.filter(
        request_id=OuterRef("pk")
    ).order_by("-sequence")
    requests = ConfigurationChangeRequest.objects.filter(authority="admin").annotate(
        current_state=Subquery(latest.values("state")[:1]),
        current_since=Subquery(latest.values("created_at")[:1]),
    )
    ended = requests.filter(
        Q(current_state="failed", current_since__gte=paused)
        | Q(current_state__in=UNFINISHED) & ~Q(base_id=active)
    ).order_by("created_at", "pk")
    lost = [change for change in ended if changes_mail(change.patch)]
    if not lost:
        return []
    later = list(
        requests.exclude(current_state="cancelled").filter(
            created_at__gt=lost[0].created_at
        )
    )
    return [
        _named(change, reader_id)
        for change in lost
        if _still_lost(
            change.patch,
            [each.patch for each in later if each.created_at > change.created_at],
            # What a removal that never came removed is still there.
            [
                each.patch
                for each in later
                if each.created_at > change.created_at
                and (
                    each.current_state == "applied"
                    or (each.current_state in UNFINISHED and each.base_id == active)
                )
            ],
        )
    ]


def _still_lost(patch, later, effective):
    """Whether what ``patch`` changes in the campaign's email was neither changed
    again by the ``later`` patches nor removed by the ``effective`` ones."""
    removed = {
        item["id"]
        for each in effective
        for item in each
        if item["section"] == "schedules" and item["operation"] == "remove"
    }
    schedules = {item["id"] for item in patch if item["section"] == "schedules"}
    if schedules and schedules <= removed:
        # Its emails' texts are of no use without them.
        patch = [item for item in patch if item["section"] != "content"]
    left = [item for item in patch if item["id"] not in removed]
    return bool(_fields(left) - {field for each in later for field in _fields(each)})


def _fields(patch):
    """The fields of the campaign's email that a change's ``patch`` sets, each with
    its record. A record that is new each time it is made is named by what it is: a
    corrected text by its email's slot, an added schedule by its kind and its
    report's name or its date."""
    found = set()
    for item in filter(_changes_mail, patch):
        values = item.get("values") or {}
        record = item["id"]
        if item["section"] == "content":
            record = values.get("slot")
        elif item["section"] == "schedules" and item["operation"] == "add":
            record = (
                "added",
                values.get("kind"),
                values.get("name"),
                values.get("date"),
            )
        fields = values.keys() & _DATES if item["section"] == "campaigns" else values
        found |= {(item["section"], record, field) for field in fields or [None]}
    return found


def _overdue(change, campaign):
    """Whether ``change``, which no email holds, should have been applied by now.

    Counted from the last moment at which an email can still have held it: when
    it was recorded, mail was paused, or an email of a schedule was sent or
    settled. An email that failed and was tried again since then was let go
    because the change was overdue already, so it doesn't start the count again:
    otherwise only one failed email could go every 20 minutes (#4122). Nor does one
    that Send now or a retry of its preparation had made since then (``_by_hand``,
    #4129). A time still to come (a rehearsal's clock) says nothing.
    """
    from parishkit.stewardship.jobs.delivery_resolution_models import (
        DeliveryResolution,
    )
    from parishkit.stewardship.jobs.outbox_models import OutboxMessage

    from .admin_editing import database_now

    now = database_now()
    scheduled = OutboxMessage.objects.filter(
        campaign_id=campaign.pk, purpose__in=_SCHEDULED
    )
    again = DeliveryResolution.objects.filter(
        action__in=("retry_failed", "retry_unsent"), created_at__gt=change.created_at
    )
    moments = (
        change.created_at,
        campaign.paused_at,
        DeliveryResolution.objects.filter(
            action__in=_SETTLES, message_id__in=scheduled.values("pk")
        ).aggregate(at=Max("created_at"))["at"],
        scheduled.exclude(pk__in=again.values("message_id"))
        .exclude(_by_hand(change.created_at))
        .aggregate(at=Max("finished_at"))["at"],
    )
    free = max((at for at in moments if at is not None and at <= now), default=now)
    return now - free >= timedelta(seconds=OVERDUE_SECONDS)


def _by_hand(since):
    """The emails that a person had made after ``since``: a report's Send now, and
    what a Retry on Background work prepared."""
    from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence
    from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.reports.report_email_models import (
        ReportEmailManualRequest,
        ReportEmailRecipient,
    )

    # A Send now's request and its preparation share their id.
    sent_now = ReportEmailManualRequest.objects.filter(created_at__gt=since)
    retried = TaskRun.objects.filter(
        retry_command_id__isnull=False, created_at__gt=since
    ).values("root_id")
    reports = ReportEmailRecipient.objects.filter(outbox__isnull=False).filter(
        Q(snapshot__preparation_id__in=sent_now.values("pk"))
        | Q(snapshot__preparation__task_id__in=retried)
    )
    families = ScheduleOccurrence.objects.filter(
        outbox_id__isnull=False,
        pk__in=FamilyMailPreparation.objects.filter(task_id__in=retried).values(
            "occurrence_id"
        ),
    )
    return Q(pk__in=reports.values("outbox_id")) | Q(
        pk__in=families.values("outbox_id")
    )


def queued_documents():
    """The configuration in use, then what each unfinished change would make of it.

    Nothing without such a change. One that can't be built is never applied, and is
    left out. The mail sender asks too (#4144), and its login may not read the
    parish's settings: so the configuration in use is its own stored document,
    checked by its digest, and not the tables made from it.
    """
    from .authority import parse_version
    from .configuration_schema import validator_for
    from .content_trust import trusted_content
    from .request_models import ConfigurationChangeRequest
    from .request_patch import build_candidate
    from .runtime_models import SystemConfiguration

    runtime = SystemConfiguration.objects.first()
    queue = [] if runtime is None else list(_queue(runtime))
    if not queue:
        return []
    active = runtime.active_configuration
    # Its texts were checked under the rules in force when it was applied.
    with trusted_content():
        base = parse_version(
            active.canonical_document,
            validate_sections=validator_for(active.validation_schema),
        )
    if base.digest != active.digest:
        raise ConfigError("The configuration in use differs from its digest.")
    documents = [base.document()]
    for request in ConfigurationChangeRequest.objects.filter(pk__in=queue):
        try:
            made = build_candidate(
                base,
                request.patch,
                candidate_id=request.candidate_version_id,
                request_schema=request.request_schema,
            )
        except ConfigError:
            continue
        documents.append(made.candidate.document())
    return documents


def _optional(read, *arguments):
    """``read``'s answer, or None (logged) when it fails: the reason is extra, and
    every review of a settings change reads it."""
    try:
        with transaction.atomic():
            return read(*arguments)
    except (ConfigError, DatabaseError, LookupError, ValueError) as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping="change_wait",
        )
        return None


def _queue(runtime):
    """The unfinished changes' ids, in the installer's order.

    A change made from settings that have changed since is passed over: it is
    refused at the next pass, so it holds nothing.
    """
    from parishkit.stewardship.runtime_process import configuration_queue

    return configuration_queue().filter(base_id=runtime.active_configuration_id)


def _next():
    """The change the installer would take next and the runtime row, or None."""
    from .request_models import ConfigurationChangeRequest
    from .runtime_models import SystemConfiguration

    runtime = SystemConfiguration.objects.first()
    if runtime is None:
        return None
    first = ConfigurationChangeRequest.objects.filter(
        pk=_queue(runtime).first()
    ).first()
    return None if first is None else (first, runtime)


def _mail_wait(status, reader_id):
    """``mail_wait`` for an unfinished change, letting a failed read out."""
    found = _next()
    if found is None:
        return None
    first, runtime = found
    if first.pk == status.request_id:
        return _held(first, runtime)
    if status.base_digest != runtime.active_configuration.digest:
        return None
    return _behind(first, runtime, reader_id)


def _waiting_change(reader_id):
    """``waiting_change``, letting a failed read out."""
    found = _next()
    return None if found is None else _behind(*found, reader_id)


def _behind(first, runtime, reader_id):
    """The wait of a change behind ``first``, or None while that one only takes
    the usual seconds."""
    from .admin_editing import database_now

    held = _held(first, runtime)
    if held is None:
        if database_now() - first.created_at < timedelta(seconds=WAITING_SECONDS):
            return None
        held = MailWait(known=False)
    return replace(
        held,
        earlier=_named(first, reader_id),
        outgoing=_goes_out(runtime, runtime.current_campaign),
    )


def _goes_out(runtime, campaign):
    """Whether ``campaign``'s live mail goes out: nobody has paused it."""
    return (
        campaign is not None
        and runtime.mode == "production"
        and campaign.state in {"scheduled", "active"}
        and not campaign.delivery_paused
    )


def _named(request, reader_id):
    """``request`` as an ``EarlierChange`` for this reader."""
    from .actor_names import actor_names, actor_of
    from .configuration_request_reads import readable_status

    own = str(request.actor_id) == str(reader_id)
    try:
        readable_status(request.pk, reader_id)
        url = reverse("admin:configuration_request", args=[request.pk])
    except LookupError:
        url = ""
    return EarlierChange(
        request.created_at,
        None
        if own
        else actor_of(
            actor_names([request.actor_id]), request.actor_id, _("a former user")
        ),
        url,
    )


def _applied_instead(status, reader_id):
    """``applied_instead`` for such a failure, letting a failed read out."""
    from .request_models import ConfigurationChangeRequest
    from .runtime_models import ConfigurationActivation

    requests = ConfigurationChangeRequest.objects
    made_at = requests.filter(pk=status.request_id).values("created_at")[:1]
    activation = (
        ConfigurationActivation.objects.filter(
            predecessor__digest=status.base_digest, request__created_at__lt=made_at
        )
        .select_related("request")
        .order_by("sequence")
        .first()
    )
    # One made on the server has no Administrator to name.
    if activation is None or activation.request.authority != "admin":
        return None
    return _named(activation.request, reader_id)


def _follows_another(status):
    """``follows_another``, letting a failed read out."""
    from .request_models import ConfigurationChangeRequest

    requests = ConfigurationChangeRequest.objects
    made_at = requests.filter(pk=status.request_id).values("created_at")[:1]
    return requests.filter(
        base__digest=status.base_digest, created_at__lt=made_at
    ).exists()


def _held(request, runtime):
    """The ``MailWait`` of ``request``, the installer's next change, or None."""
    from parishkit.stewardship.campaigns.admission import (
        CampaignAdmissionUnavailable,
        schedules_in_flight,
    )
    from parishkit.stewardship.campaigns.models import Campaign

    from .request_admission import intake_base
    from .request_patch import build_candidate
    from .schedule_preview import work_summary

    if not SECTIONS & {item["section"] for item in request.patch}:
        return None
    # The usual case, answered before the whole candidate is built.
    work = work_summary(runtime.current_campaign_id)
    if not any(counts["blocking"] for counts in work.values()):
        return None
    campaigns = {
        str(row.pk): row
        for row in Campaign.objects.select_related("active_configuration")
    }
    owner = str(runtime.current_campaign_id)
    try:
        _, base = intake_base(runtime.active_configuration.digest)
        made = build_candidate(
            base,
            request.patch,
            candidate_id=request.candidate_version_id,
            request_schema=request.request_schema,
        )
        definitions = list(
            schedules_in_flight(
                made.candidate.document(),
                runtime,
                campaigns,
                schedule_work={owner: work},
            )
        )
    except (CampaignAdmissionUnavailable, ConfigError):
        return None
    if not definitions:
        return None
    return _wait(definitions) or MailWait(pausable=_goes_out(runtime, campaigns[owner]))


def _wait(definitions):
    """The wait for these schedules' unsettled emails, or None without one.

    One unsettled email links its own page; several, Sent mail's list of
    them. An email's mode need not be the site's, so the list is of the first
    one's; once those are settled the link leads to the others.
    """
    with connection.cursor() as cursor:
        cursor.execute(_UNSETTLED, {"held": list(definitions)})
        emails = cursor.fetchall()
    if not emails:
        return None
    if len(emails) == 1:
        return MailWait(1, reverse("admin:delivery", args=[emails[0][0]]))
    query = urlencode({"state": "needs_review", "mode": emails[0][1]})
    return MailWait(len(emails), f"{reverse('admin:deliveries')}?{query}")
