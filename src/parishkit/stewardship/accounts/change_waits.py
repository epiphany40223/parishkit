"""Why a confirmed configuration change is not applied yet (#4055).

A change that replaces a mail schedule (a new text for an email it sends, a
new date or time, the campaign's dates, a report email's settings) waits in
the configuration installer while an email of that schedule is still being
sent or is Not sure it arrived (``campaigns.admission``). The installer only
tries again, so Change status reads the reason here.

It is the installer's own rule (``admission.schedules_in_flight``), on the same
candidate, for the change the installer would take next. A change recorded
behind that one, from the same settings, is told so: once the first is
applied, the installer refuses the second as made from old settings.

The web login only reads: the queue, the configuration, the schedules' counts
(``stewardship_schedule_work_summary``), and the ids, modes and states of the
emails. It never runs the whole admission check, which may read what only the
installer's login may. The reason is optional: a failed read is logged, and
the page keeps its usual words.
"""

import logging
from dataclasses import dataclass
from urllib.parse import urlencode

from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from parishkit.config import ConfigError
from parishkit.stewardship.observability import Event, emit_failure

# The states of a change the installer has not finished with.
UNFINISHED = frozenset({"staged", "validating", "prepared", "yaml_activated"})
# The sections whose changes can replace a mail schedule.
SECTIONS = frozenset({"campaigns", "schedules"})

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
class MailWait:
    """What a change waits for: emails, or an earlier change that they hold.

    ``unsettled`` counts the emails Not sure it arrived, which a person settles
    at ``url``; 0 while some are only still being sent, which ends by itself.
    ``pausable`` says that pausing mail would end it sooner. ``earlier`` is for
    a change behind the held one, whose own status is at ``url`` ("" when this
    reader may not see it).
    """

    unsettled: int = 0
    url: str = ""
    pausable: bool = False
    earlier: bool = False


def mail_wait(status, reader_id):
    """The ``MailWait`` that holds the change ``status`` names now, or None.

    ``status`` is the ``RequestStatus`` Change status shows ``reader_id``. None
    too for a change that waits for any other reason, or when the reason could
    not be read: in a savepoint, so the page's later reads still work.
    """
    if status.state not in UNFINISHED:
        return None
    try:
        with transaction.atomic():
            return _mail_wait(status, reader_id)
    except DatabaseError as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping="change_wait",
        )
        return None


def _mail_wait(status, reader_id):
    """``mail_wait`` for an unfinished change, letting a failed read out."""
    from parishkit.stewardship.runtime_process import next_configuration_request

    from .configuration_request_reads import readable_status
    from .request_models import ConfigurationChangeRequest
    from .runtime_models import SystemConfiguration

    runtime = SystemConfiguration.objects.first()
    first = ConfigurationChangeRequest.objects.filter(
        pk=next_configuration_request()
    ).first()
    if (
        runtime is None
        or first is None
        # Made from settings that have changed since: refused, not held.
        or runtime.active_configuration_id != first.base_id
        or status.base_digest != runtime.active_configuration.digest
        or (held := _held(first, runtime)) is None
    ):
        return None
    if first.pk == status.request_id:
        return held
    try:
        readable_status(first.pk, reader_id)
    except LookupError:
        return MailWait(earlier=True)
    return MailWait(
        earlier=True, url=reverse("admin:configuration_request", args=[first.pk])
    )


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
    campaign = campaigns[owner]
    return _wait(definitions) or MailWait(
        # Live mail that nobody has paused yet.
        pausable=runtime.mode == "production"
        and campaign.state in {"scheduled", "active"}
        and not campaign.delivery_paused
    )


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
