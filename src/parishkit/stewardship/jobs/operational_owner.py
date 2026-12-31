"""The operational alert owner: current Administrators, rechecked at send.

Of several alerts of one incident that wait, such as after a mail outage, each
person gets the newest (background-processing specification, "Alerts that waited
for mail").
"""

from datetime import timedelta
from uuid import UUID

from django.db.models import Count, F, OuterRef, Q, Subquery

from parishkit.stewardship.accounts.configuration_models import (
    AppliedIntegration,
    Parish,
)
from parishkit.stewardship.accounts.models import AddressRule
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.domain import SystemMode

from .alert_owner import AlertOwner
from .family_mail_dispatch import FamilyDeliveryHeld
from .models import TaskRun
from .operational_models import (
    OperationalCohort,
    OperationalNotice,
    OperationalRecipient,
    unowned_notices,
)
from .operational_routing import current_mail, notice_alert
from .ownership import database_now

TASK_TYPE = "operational_prepare"
NAMESPACE = UUID("fed3b97f-3692-4672-a7d1-f559a0fa71b1")


def _configured():
    """Before initial setup supplies routing, retain notices without failed jobs."""
    version = SystemConfiguration.objects.values_list(
        "active_configuration_id", flat=True
    ).first()
    return (
        version is not None
        and Parish.objects.filter(configuration_id=version).exists()
        and AddressRule.objects.filter(
            configuration_id=version, roles__contains=["administrator"]
        ).exists()
        and AppliedIntegration.objects.filter(
            configuration_id=version, kind="email"
        ).exists()
    )


def _pending(limit):
    """Notices not yet owned by a preparation Task, oldest first."""
    return tuple(unowned_notices(TASK_TYPE)[:limit])


# The routing reader, the envelope compiler and the private submitter are
# looked up on their engine modules at call time: those module names are the
# seams the operational suites replace to stand in for a provider or a race.


def _mail_render(**kwargs):
    """Compile through the fanout module's name."""
    from . import operational_fanout

    return operational_fanout.mail_render(**kwargs)


def _submit(*args, **kwargs):
    """Submit through the MAIL module's name."""
    from . import operational_mail_tasks

    return operational_mail_tasks.submit_operational_mail(*args, **kwargs)


def _capture(row, claim, store):
    """Freeze the current Administrators under the current routing."""
    from . import operational_fanout

    route = operational_fanout.current_routing(store)
    if route.sender is None or route.reply_to is None or not route.admins:
        raise FamilyDeliveryHeld("Operational routing is not configured yet.")
    return OperationalCohort.objects.create(
        notice_id=row.domain_request_id,
        configuration_id=route.configuration_id,
        parish=Parish.objects.get(configuration_id=route.configuration_id),
        mode=route.mode.value,
        addresses=list(route.admins),
        recipient_count=len(route.admins),
        slack_channel=route.slack_channel,
        run_id=claim.run_id,
        fence=claim.fence,
        worker_id=claim.worker_id,
        actor_id=claim.worker_id,
        correlation_id=claim.run_id,
    )


def _recipient_current(message):
    """Only the private mail process needs the exact address reauthorization."""
    address = (
        OperationalRecipient.objects.only("address").get(outbox_id=message.pk).address
    )
    version = SystemConfiguration.objects.values_list(
        "active_configuration_id", flat=True
    ).get()
    return AddressRule.objects.filter(
        configuration_id=version, email=address, roles__contains=["administrator"]
    ).exists()


# How soon a later alert must be due for an older one to wait for it: longer than
# the usual wait between two tries (``retry_delay``, 10 minutes at most), shorter
# than the wait at a sending limit (15 minutes or more), and nothing against a
# clock that was set back.
LATER_WITHIN = timedelta(minutes=12)


def _later_alerts(message):
    """The emails of later notices of this one's incident to the same address.

    The incident's version says which notice is later, never a time, which may
    lie ahead of a clock that was set back.
    """
    address, incident, version = OperationalRecipient.objects.values_list(
        "address",
        "cohort__notice__incident_id",
        "cohort__notice__incident_version",
    ).get(outbox_id=message.pk)
    return OperationalRecipient.objects.filter(
        address=address,
        cohort__notice__incident_id=incident,
        cohort__notice__incident_version__gt=version,
    )


def _overtaken(message):
    """Whether a later notice of the same incident reached this person (#4434).

    Only a delivered one counts, so no alert is lost: one that failed, was
    cancelled, or is not sure to have arrived replaces nothing.
    """
    return _later_alerts(message).filter(outbox__state="delivered").exists()


def _gives_way(message):
    """Whether a later notice of the same incident is about to go out instead.

    After a mail outage the newest goes first, and the older ones are then
    cancelled (``_overtaken``) or, if it could not be sent, go after all. A later
    one holds nothing back when nothing sends it any more (its Task ended), when
    it is not due soon, or while its own notice is still being prepared. Nor does
    any once one arrived: this email is then taken only to be cancelled, at once.
    """
    if _overtaken(message):
        return False
    newest = TaskRun.objects.filter(root_id=OuterRef("outbox__task_id")).order_by(
        "-retry_sequence"
    )
    prepared = (
        OperationalRecipient.objects.filter(cohort_id=OuterRef("cohort_id"))
        .order_by()
        .values("cohort_id")
        .annotate(count=Count("pk"))
        .values("count")
    )
    return (
        _later_alerts(message)
        .filter(outbox__state__in=("pending", "retry_wait", "submitting"))
        .annotate(
            task_state=Subquery(newest.values("state")[:1]),
            task_due=Subquery(newest.values("not_before")[:1]),
            prepared=Subquery(prepared),
        )
        .filter(
            Q(prepared=F("cohort__recipient_count")),
            Q(task_state__in=("running", "abandoned"))
            | Q(
                task_state__in=("queued", "retry_wait"),
                task_due__lte=database_now() + LATER_WITHIN,
            ),
        )
        .exists()
    )


OPERATIONAL = AlertOwner(
    purpose="operational",
    label="Operational",
    task_type=TASK_TYPE,
    namespace=NAMESPACE,
    source_field="notice_id",
    cohort_model=OperationalCohort,
    recipient_model=OperationalRecipient,
    cohort_table="stewardship_ops_cohort",
    recipient_table="stewardship_ops_recipient",
    configured=_configured,
    pending_sources=_pending,
    source_exists=lambda notice_id: OperationalNotice.objects.filter(
        pk=notice_id
    ).exists(),
    capture=_capture,
    alert=lambda cohort, mode: notice_alert(
        cohort.notice_id, SystemMode(mode), cohort.configuration_id
    ),
    mail_render=_mail_render,
    current_mail=lambda store, cohort, address, semantic_key: current_mail(
        store, notice_id=cohort.notice_id, address=address, semantic_key=semantic_key
    ),
    recipient_current=_recipient_current,
    submit=_submit,
    gives_way=_gives_way,
    overtaken=_overtaken,
)
