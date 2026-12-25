"""Alert Administrators to mail that nothing sends without a person (#3724, #3734).

Two incidents, judged once a minute by the operational collector, in the
general worker, from what is stored. Nothing is written where mail is prepared
or sent. Each alerts at once, then once a day while a person is still needed.

- ``mail_preparation_failed``: go-live prepares all mail already due, and holds
  every invitation, reminder and report email until that is done. The task that
  does it has used its last try (``send_progress.mail_preparation``). It ends
  once the preparation completes. After Retry it neither repeats nor ends,
  until that is decided.
- ``send_emails_failed``: an invitation, reminder or report email failed for
  good before the mail service took it: its delivery did (``stuck_mail``), or
  its own preparation, so that no email exists. One alert stands for all of
  them. It ends once none was left for ``SETTLED``, so that quick retries that
  fail again don't end and open it in turn, or at once when the site changes
  between Testing and Production.

Only the current campaign's emails of the current mode count, in Testing as in
Production. Mail held by a pause, a stop or a halted sender has no failed task,
so it is neither. An email that failed and that nobody can try again any more
is not counted (``_WANTED``); one that only a pause holds back is. During a
restore review nothing is judged.
"""

from datetime import timedelta

from django.db import connection
from django.db.models import F

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.runtime_models import CampaignTransition
from parishkit.stewardship.campaigns.work_locks import require_work_order

from .operational_content import IncidentKind, IncidentLevel
from .operational_models import OperationalIncident
from .operational_policy import IncidentPolicy
from .operational_storage import record_observation, record_recovery
from .ownership import database_now
from .send_progress import (
    PREPARATION_FAILED,
    PREPARATION_FAILED_SQL,
    mail_preparation,
)
from .stuck_mail import STUCK_SQL

KINDS = (IncidentKind.MAIL_PREPARATION_FAILED, IncidentKind.SEND_EMAILS_FAILED)
# Not the parish's own policy, whose minutes are for faults seen again and
# again: these are observed every minute, and so repeat once a day.
_DAY = int(timedelta(days=1).total_seconds())
POLICY = IncidentPolicy(suppression_seconds=_DAY, escalation_seconds=_DAY)
# How long after such an email was last seen ``send_emails_failed`` ends: longer
# than the five automatic tries of one that is tried again. The slowest, when
# each worker is lost and its lease must first run out:
# - a report's preparation: waits of 1+2+4+8 minutes and 5 leases of 1, so 20;
# - a Family's preparation: waits of 0.5+1+2+4 and 5 leases of 1, so 12.5;
# - a delivery in a batch: 4 waits of 0.5 and 5 leases of 4, so 22.
# The rest is for the work itself and until a worker takes each try. A hold,
# such as a sending limit, can last longer; the alert then ends before it.
SETTLED = timedelta(minutes=30)

# Whether the invitation or reminder of the occurrence ``l`` can still be
# sent: the part of ``stewardship_delivery_retry_admitted_v1`` that doesn't
# pass by itself. Its schedule, Production cycle and campaign are still the
# current ones, and its Family can be emailed, has not answered and has no
# other email that covers this one.
_WANTED = (
    "EXISTS (SELECT 1 FROM stewardship_schedule_definition d "
    "JOIN stewardship_campaign c ON c.id=d.campaign_id "
    "JOIN stewardship_campaign_configuration p ON p.id=c.active_configuration_id "
    "JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id "
    "JOIN stewardship_family_campaign f ON f.campaign_id=c.id AND f.id="
    "CASE WHEN l.target LIKE 'family:%%' THEN substr(l.target,8)::uuid END "
    "WHERE d.id=l.definition_id AND d.current_revision_id=l.revision_id "
    "AND p.ends_at>public.stewardship_campaign_now_v1() "
    "AND f.active AND f.email_eligible AND f.email_deliverable "
    "AND NOT public.stewardship_schedule_slot_excluded_v1("
    "l.definition_id,l.mode,l.target,l.slot) "
    "AND CASE l.mode WHEN 'production' THEN c.state IN ('scheduled','active') "
    "AND l.production_cycle=c.production_cycle AND f.effective_submission_id IS NULL "
    "ELSE NOT EXISTS (SELECT 1 FROM stewardship_submission s "
    "WHERE s.family_id=f.id AND s.mode='test' "
    "AND s.rehearsal_epoch_id=k.rehearsal_epoch_id) END)"
)
# An email that failed before it was sent. The waiting ones are found by
# (campaign_id, state), and each costs one index probe of its task's runs; only
# a failed one is looked at further, which CASE makes sure of. A Family
# email's semantic key is its occurrence. A report email is judged as its
# dispatch would, but for a pause (the function's second argument).
_STUCK_EMAIL = (
    "SELECT 1 FROM stewardship_outbox_message m "
    "WHERE m.campaign_id=%(campaign)s AND m.mode=%(mode)s "
    "AND m.state IN ('pending','retry_wait') "
    "AND m.purpose IN ('initial','reminder','admin_report') "
    "AND CASE WHEN NOT " + STUCK_SQL.format(m="m") + " THEN false "
    "WHEN m.purpose='admin_report' "
    "THEN public.stewardship_report_email_dispatch_live_v1(m.id,true) "
    "ELSE (m.mode='production' OR m.rehearsal_epoch_id=(SELECT k.rehearsal_epoch_id "
    "FROM stewardship_campaign_credentials k WHERE k.campaign_id=m.campaign_id)) "
    "AND EXISTS (SELECT 1 FROM stewardship_schedule_occurrence l "
    "WHERE l.id=m.semantic_key AND l.outbox_id=m.id AND " + _WANTED + ") END"
)
# An invitation or reminder whose preparation failed, so that it has no email.
# The open occurrences of the campaign's current sends are read by index
# (state, due_at), with the rule's two probes each.
_UNPREPARED_FAMILY_EMAIL = (
    "SELECT 1 FROM stewardship_schedule_definition s "
    "JOIN stewardship_schedule_occurrence l ON l.definition_id=s.id "
    "AND l.revision_id=s.current_revision_id "
    "CROSS JOIN LATERAL ("
    + PREPARATION_FAILED_SQL.format(mode="%(mode)s", campaign="%(campaign)s")
    + ") t WHERE s.campaign_id=%(campaign)s AND s.kind IN ('initial','reminder') "
    "AND l.mode=%(mode)s AND l.state IN ('pending','running') "
    "AND l.outbox_id IS NULL AND CASE WHEN t.failed THEN " + _WANTED + " ELSE false END"
)
# A report's send whose preparation failed, while its Retry is still admitted
# (``report_email_tasks.disposition``). The table has one row per sending. One
# that failed before it chose its occurrence owns no send: the scheduler makes a
# new preparation for the same dates, so once a later one is complete, nothing
# is left to retry.
_UNPREPARED_REPORT = (
    "SELECT 1 FROM stewardship_schedule_definition s "
    "JOIN stewardship_report_email_preparation p ON p.definition_id=s.id "
    "AND p.mode=%(mode)s AND p.revision_id=s.current_revision_id "
    "WHERE s.campaign_id=%(campaign)s AND s.kind='report' "
    "AND p.phase NOT IN ('complete','cancelled') "
    "AND CASE WHEN (SELECT r.state FROM stewardship_task_run r "
    "WHERE r.root_id=p.task_id ORDER BY r.retry_sequence DESC LIMIT 1)='failed' "
    "THEN CASE WHEN p.occurrence_id IS NULL THEN NOT EXISTS (SELECT 1 "
    "FROM stewardship_report_email_preparation n "
    "WHERE n.definition_id=p.definition_id AND n.mode=p.mode "
    "AND n.revision_id=p.revision_id "
    "AND n.rehearsal_epoch_id IS NOT DISTINCT FROM p.rehearsal_epoch_id "
    "AND n.phase='complete' AND n.created_at>p.created_at) "
    "ELSE EXISTS (SELECT 1 FROM stewardship_schedule_occurrence o "
    "WHERE o.id=p.occurrence_id AND o.state='pending') END "
    "AND public.stewardship_report_email_scope_v1(p.campaign_id,p.revision_id,"
    "p.campaign_configuration_id,p.mode,p.rehearsal_epoch_id) ELSE false END"
)
_ANY_FAILED = (
    f"SELECT EXISTS ({_STUCK_EMAIL}) OR EXISTS ({_UNPREPARED_FAMILY_EMAIL}) "
    f"OR EXISTS ({_UNPREPARED_REPORT})"
)


def needs_failed_send_observation():
    """Whether an incident of either kind is open and may need resolving.

    The scheduler asks, whose login may read only the columns this names.
    """
    return OperationalIncident.objects.filter(
        kind__in=KINDS, resolved_at__isnull=True
    ).exists()


def observe_mail_preparation():
    """Open, repeat or end ``mail_preparation_failed``."""
    kind = IncidentKind.MAIL_PREPARATION_FAILED
    scope, row = _judged(kind)
    if scope is None:
        return
    state = mail_preparation(*scope)
    if state == PREPARATION_FAILED:
        record_observation(kind, IncidentLevel.CRITICAL, policy=POLICY)
    elif state is None and row is not None:
        record_recovery(kind)


def observe_failed_sends():
    """Open, repeat or end ``send_emails_failed``.

    Each observation renews the incident's ``last_seen``, which ``SETTLED`` is
    counted from. An incident of the mode the site has left ends first, so
    that a failure right after go-live alerts at once, as its own.
    """
    kind = IncidentKind.SEND_EMAILS_FAILED
    scope, row = _judged(kind)
    if scope is None:
        return
    if row is not None and _mode_changed_since(row.last_seen):
        record_recovery(kind)
    elif any_failed(*scope):
        record_observation(kind, IncidentLevel.CRITICAL, policy=POLICY)
    elif row is not None and database_now() - row.last_seen >= SETTLED:
        record_recovery(kind)


def _judged(kind):
    """((campaign id, mode), the open incident or None), or two Nones when
    nothing can be judged now.

    That is during a restore review, whose mail waits for its own decisions,
    and after a clock that ran ahead was put right: the database refuses any
    change to an incident last seen at a time still to come.
    """
    require_work_order()
    runtime = SystemConfiguration.objects.values_list(
        "current_campaign_id", "mode", "restore_review_required"
    ).first()
    row = OperationalIncident.objects.filter(
        kind=kind, resolved_at__isnull=True
    ).first()
    if (
        runtime is None
        or runtime[2]
        or (row is not None and database_now() < row.last_seen)
    ):
        return None, None
    return runtime[:2], row


def _mode_changed_since(instant):
    """Whether a campaign went live, or back to Testing, after ``instant``."""
    return (
        CampaignTransition.objects.filter(created_at__gt=instant)
        .exclude(after_mode=F("before_mode"))
        .exists()
    )


def any_failed(campaign_id, mode):
    """Whether an email of a send failed before it was sent and waits for a person."""
    with connection.cursor() as cursor:
        cursor.execute(_ANY_FAILED, {"campaign": campaign_id, "mode": mode})
        return cursor.fetchone()[0]
