"""Safe installation progress on the existing original-login cancellation surface."""

from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.source.failure_notice import changed_notice

from .models import PortalSession
from .request_models import ConfigurationRequestCheckpoint
from .secret_models import CredentialConsumerAcknowledgement
from .sessions import database_now
from .setup_cancellation import _owned
from .setup_install_models import SetupCredentialInstallation, SetupPreparationReceipt
from .setup_load_again import offer
from .setup_models import SetupConfigurationIntent, SetupDraftSection
from .setup_staging import _status, _window


def _last_failure(source):
    """The closed failure word and HTTP status that ended the final load.

    Each failed read logs its ``failure`` word (and a ParishSoft error
    answer's ``status``) with the task's id and outcome (``source.failures``),
    so the Finishing setup page can say what went wrong (#2201). Only a load
    that failed for good has a reason: its permanent failure's entry, never
    an earlier retry's; an abandoned or cancelled load gets the generic
    words. The read is bounded to entries logged since the load was queued,
    one setup's final load on a new install's small log. Empty otherwise;
    never provider text.
    """
    from parishkit.stewardship.audit.models import OperationalLog
    from parishkit.stewardship.audit.schemas import Outcome

    if source["state"] != "failed":
        return {}
    context = (
        OperationalLog.objects.filter(
            created_at__gte=source["created_at"],
            context__task_id=str(source["id"]),
            context__outcome=str(Outcome.FAILED),
            context__has_key="failure",
        )
        .order_by("-created_at", "-id")
        .values_list("context", flat=True)
        .first()
    )
    if not context:
        return {}
    return {
        "failure": context["failure"],
        "failure_status": context.get("status"),
        # Which check a shifted read failed (#2911), so a contact list cut
        # short keeps the unusable-data words (setup_finishing.source_failed).
        "failure_shift": context.get("shift"),
        # The failed attempt the entry counted, for "All n attempts
        # failed" after a shifted read (#2911), as its Background task says.
        "failure_attempts": context.get("attempt"),
    }


def _final_load(service, preparation_id, owner_id):
    """The final load's newest run as the Finishing setup page shows it.

    Its state, phase, progress, how many times Load again ran it
    (``retry_sequence``) and, once it failed for good, why
    (``_last_failure``) and whether Load again is offered for it
    (``setup_load_again.offer``, #2506). While it waits to retry because
    ParishSoft's data changed while it was downloaded, ``notice`` says so,
    with the attempt that comes next and when (#2911; ``changed_notice``,
    one more query only in that state). None before the scheduler queued
    the load.
    """
    source = (
        TaskRun.objects.filter(
            task_type="setup_finalize",
            domain_request_id=preparation_id,
            initiated_by_id=owner_id,
        )
        .order_by("-created_at", "-id")
        .values(
            "id",
            "state",
            "created_at",
            "phase",
            "progress_current",
            "progress_total",
            "root_id",
            "retry_sequence",
            "initiated_by_id",
            "action",
            "updated_at",
            "not_before",
        )
        .first()
    )
    if source is None:
        return None
    source["notice"] = (
        changed_notice(source) if source["state"] == "retry_wait" else None
    )
    source["progress"] = Percentage(
        source["progress_current"], source["progress_total"]
    )
    source |= _last_failure(source)
    source["load_again"] = offer(service.store, preparation_id, source)
    return source


def finalization_status(request, service):
    """Return only exact-owning metadata; do not renew idle time or grant editing."""
    with work_transaction():
        _, attempt = _owned(request, service)
        intent = SetupConfigurationIntent.objects.get(attempt=attempt)
        latest = (
            ConfigurationRequestCheckpoint.objects.filter(request=intent.request)
            .order_by("-sequence")
            .values("state", "failure_code")
            .first()
        )
        checkpoint = latest["state"] if latest else None
        credentials = list(
            SetupCredentialInstallation.objects.filter(readiness__intent=intent)
            .order_by("target")
            .values(
                "target",
                "request_id",
                "request__state",
                "request__cleanup_reason",
                "request__required_consumers",
                "request__resulting_fingerprint",
                # The installation instant while awaiting acknowledgement:
                # the pickup is overdue 10 minutes later (#2228).
                "request__updated_at",
            )
        )
        # Count each credential's consumers that loaded exactly the installed
        # value; fingerprints and consumer names stay on the server.
        for item in credentials:
            loaded = dict(
                CredentialConsumerAcknowledgement.objects.filter(
                    request_id=item["request_id"]
                ).values_list("consumer", "fingerprint")
            )
            required = item["request__required_consumers"]
            item["consumers"] = len(required)
            item["acknowledged"] = sum(
                loaded.get(name) == item["request__resulting_fingerprint"]
                and loaded.get(name) is not None
                for name in required
            )
        slack = (
            SetupDraftSection.objects.filter(
                attempt=attempt, step="slack", scrubbed_at=None
            )
            .values_list("values", flat=True)
            .first()
        )
        login = PortalSession.objects.values_list("authenticated_at", flat=True).get(
            pk=attempt.session_id
        )
        prepared = SetupPreparationReceipt.objects.filter(
            readiness__intent=intent
        ).first()
        source = None
        if prepared is not None:
            source = _final_load(service, prepared.pk, attempt.owner_id)
        return {
            "attempt": _status(attempt),
            "checkpoint": checkpoint,
            "failure_code": latest["failure_code"] if latest else "",
            "confirmed_at": intent.created_at,
            "authenticated_at": login,
            "server_now": database_now(),
            # Slack is installed only when the frozen draft enabled it.
            "targets": ["parishsoft", "google_workspace"]
            + (["slack"] if (slack or {}).get("enabled") else []),
            "credentials": credentials,
            "source": source,
            "prepared": prepared is not None,
            "deadlines": _window(attempt, request.portal_session),
        }
