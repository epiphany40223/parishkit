"""Provider evidence owns alerts; delivery cooldowns never establish recovery."""

from datetime import timedelta

from django.db import connection
from django.db.models import Q

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.family_delivery import ProviderHealth
from parishkit.stewardship.observability import Event
from parishkit.stewardship.service_status import NOT_RUNNING_SECONDS

from .address_retry_models import HALTED, AddressRetry
from .family_mail_results import event_result
from .operational_content import IncidentKind, IncidentLevel
from .operational_models import OperationalIncident, OperationalLogReceipt
from .operational_policy import repeat_gap
from .operational_sources import configured_policy
from .operational_storage import record_observation, record_recovery
from .outbox_models import OutboxEvent
from .ownership import database_now
from .service_status_models import ServiceStatus

OBSERVED = (ProviderHealth.HEALTHY, ProviderHealth.UNAVAILABLE, ProviderHealth.SYSTEMIC)


def health_filter(values):
    """Select canonical result prefixes, then independently validate fetched facts.

    result_evidence uses sorted compact JSON, making health its first member.
    Avoid casting arbitrary historical/manual evidence text to JSON in SQL.
    A matching prefix is only a query bound: event_result still verifies the
    protocol, complete typed outcome and its immutable evidence digests.
    """
    query = Q(pk__in=[])
    for value in values:
        query |= Q(evidence_note__startswith='{"health":"' + value.value + '",')
    return query


def provider_identity(configuration_id):
    """Use the same SQL-derived transport identity as the immutable result owner."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_mail_provider_identity_v1(%s)", [configuration_id]
        )
        return cursor.fetchone()[0]


def observed_results(configuration_id):
    """Read only completed, typed SMTP evidence for the same transport identity."""
    identity = provider_identity(configuration_id)
    if not identity:
        return OutboxEvent.objects.none()
    return (
        OutboxEvent.objects.filter(
            previous_state="submitting",
            reason__in=(
                "smtp_accepted",
                "smtp_transient",
                "smtp_unavailable",
                "smtp_permanent",
                "smtp_delivery_unknown",
                "smtp_systemic",
            ),
            provider_identity=identity,
            submitted_at__isnull=False,
        )
        .filter(health_filter(OBSERVED))
        .select_related("render", "message")
        .order_by("-created_at", "-pk")
    )


def needs_mail_observation():
    """Metadata-only scheduling remains available during source admission holds.

    A follow-up's halt is not looked for here: a follow-up sends only where
    source work is admitted, and the collector then runs every minute anyway.
    """
    require_work_order()
    return OperationalIncident.objects.filter(
        kind=IncidentKind.MAIL_PROVIDER_UNAVAILABLE, resolved_at__isnull=True
    ).exists()


def follow_up_halted_at():
    """When an address follow-up last halted Family mail, or None."""
    return (
        AddressRetry.objects.filter(reason=HALTED)
        .order_by("-finished_at")
        .values_list("finished_at", flat=True)
        .first()
    )


def observe_follow_up_halt():
    """Raise the alert for a halt that an address follow-up met, once (#3866).

    A follow-up's outcome is no outbox event, so the trigger that alerts for
    every other email (schema/mail_health.sql) never sees it, and once Family
    mail is halted no email is sent that would. Its stored outcome opens the
    same incident here, or counts in the open one, under the same suppression.
    An incident last seen since the halt has taken it in, also one that ended,
    so a halt is never taken in twice and never reopens an incident.
    """
    require_work_order()
    halted = follow_up_halted_at()
    kind = IncidentKind.MAIL_PROVIDER_UNAVAILABLE
    if (
        halted is None
        or OperationalIncident.objects.filter(kind=kind, last_seen__gte=halted).exists()
    ):
        return
    record_observation(kind, IncidentLevel.CRITICAL, policy=configured_policy())


def family_results():
    """Every stored outcome of the emails that a halt of Family mail holds."""
    from .refused_row import PURPOSES

    return OutboxEvent.objects.filter(
        previous_state="submitting", message__purpose__in=PURPOSES
    )


def last_halted_at():
    """When a stored outcome last halted Family mail, or None.

    That is a result with SYSTEMIC health of an email that the halt holds, or
    a follow-up's. Results of every provider identity are read, since changing
    the sender's settings doesn't clear a halt.
    """
    sent = (
        family_results()
        .filter(health_filter((ProviderHealth.SYSTEMIC,)))
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    return max(filter(None, (sent, follow_up_halted_at())), default=None)


def sender_may_be_halted(halted):
    """Whether a mail sender that still reports is halted, or can't say yet.

    One that says it is halted is, for whatever reason. One that has not
    reported since ``halted``, the last halt, can't say yet: an email the
    other sender was just handing over may be accepted a moment after the
    halt. A sender that stopped reporting no longer counts, so a restart,
    which lifts the halt without a record, holds nothing for long.
    """
    unsure = Q(sender_state="halted")
    if halted is not None:
        unsure |= Q(reported_at__lte=halted)
    return ServiceStatus.objects.filter(
        unsure,
        service="mail-dispatch",
        reported_at__gt=database_now() - timedelta(seconds=NOT_RUNNING_SECONDS),
    ).exists()


def family_mail_stopped(halted):
    """Whether Family mail is halted, or none was accepted since its last halt.

    A halt holds Family and report emails only (#3744, #3866): the alert about
    it, a leader email or a security notice has a sender of its own, so the
    mail service may take it while Family mail stays halted. Neither that nor
    another refusal may end the incident. Two things are read: what the mail
    senders last reported, and the stored outcomes. Only a Family or report
    email handed over since ``halted``, the last halt, and accepted proves
    that mail flows again. An outage only pauses sending, so it is no halt.
    """
    return sender_may_be_halted(halted) or (
        halted is not None
        and not family_results()
        .filter(
            reason="smtp_accepted", created_at__gte=halted, submitted_at__gte=halted
        )
        .exists()
    )


def repeat_for_a_further_halt(incident, halted):
    """Tell Administrators of a halt later than the open incident's last notice.

    A halt that follows a clear (or an outage) while the incident is open is
    counted at once, but sends no notice within the repeat gap. Every other
    condition is observed again later and repeats then; a halt isn't, since
    halted senders send nothing. So the collector, which runs every minute
    while the incident is open, observes it once more when the gap is over.
    That notice is then later than the halt, so one halt sends at most one,
    and a fault that keeps coming back sends no more than any repeat does.

    Nothing is sent once the halt is over: a sender has reported since, and
    none may be halted. With no report since, it is taken to stand.
    """
    # The incident pins its own suppression window, which is all of the policy
    # that the gap reads.
    due = incident.last_notice_at + repeat_gap(incident, incident)
    if halted is None or halted <= incident.last_notice_at or database_now() < due:
        return
    reported = ServiceStatus.objects.filter(
        service="mail-dispatch", reported_at__gt=halted
    ).exclude(sender_state="halted")
    if reported.exists() and not sender_may_be_halted(halted):
        return
    record_observation(
        IncidentKind.MAIL_PROVIDER_UNAVAILABLE,
        IncidentLevel.CRITICAL,
        policy=configured_policy(),
    )


def observe_mail_health():
    """Recover only from actual current-provider proof after every failed read.

    Outcome settlement and this sampler share the work-order lock. Operational
    delivery failures can veto recovery, but cannot originate another alert.
    Delayed critical intake must finish before resolving the corresponding episode.
    After a halt of Family mail, only Family mail proves anything; until then
    a further halt is told of when its notice is due.
    """
    require_work_order()
    incident = OperationalIncident.objects.filter(
        kind=IncidentKind.MAIL_PROVIDER_UNAVAILABLE, resolved_at__isnull=True
    ).first()
    if incident is None:
        return
    halted = last_halted_at()
    if family_mail_stopped(halted):
        repeat_for_a_further_halt(incident, halted)
        return
    configuration = SystemConfiguration.objects.values_list(
        "active_configuration_id", flat=True
    ).first()
    results = observed_results(configuration)
    healthy = results.filter(health_filter((ProviderHealth.HEALTHY,))).first()
    if healthy is None or event_result(healthy).health is not ProviderHealth.HEALTHY:
        return
    failed = results.filter(
        health_filter((ProviderHealth.UNAVAILABLE, ProviderHealth.SYSTEMIC)),
        created_at__gte=healthy.submitted_at,
    ).first()
    if failed is not None:
        event_result(failed)
        return
    critical = OperationalLog.objects.filter(
        event=Event.MAIL_PROVIDER_FAILED, level="CRITICAL"
    )
    if (
        critical.filter(created_at__gte=healthy.submitted_at).exists()
        or critical.exclude(
            pk__in=OperationalLogReceipt.objects.values("log_id")
        ).exists()
    ):
        return
    record_recovery(IncidentKind.MAIL_PROVIDER_UNAVAILABLE)
