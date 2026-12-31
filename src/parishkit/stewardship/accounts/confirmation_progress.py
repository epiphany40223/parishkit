"""Passive Production status and exact, current-Admin catch-up retry controls.

The page's Retry control (``progress``'s ``control``) is signed without a
time, so every read of the same failure draws the same text: the page's
self-updating region stays unchanged between polls, and no page age
reaches the Administrator. ``retry_shown`` mints the owner's own
five-minute control (``retry``'s ``token``) at the click, from the failure
read then (admin-portal spec, "Go live page", Activation; #1585 slice 5).
"""

from uuid import UUID, uuid4

from django.core import signing
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.catchup_counts import prepared_counts
from parishkit.stewardship.campaigns.catchup_tasks import (
    admit_catchup,
    completed,
    eligible,
)
from parishkit.stewardship.campaigns.confirmation_models import ProductionConfirmation
from parishkit.stewardship.campaigns.models import ActivationCatchUpDemand
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import TaskRetryConflict, retry_failed
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    CONTROL_PREVIEW_MAX_AGE,
    load_preview,
    return_link,
)

from .admin_caller import as_caller
from .admin_editing import editable_configuration, principal
from .confirmation_digest_outcomes import digest_outcomes
from .next_mail import held_since, planned_invitation
from .withdrawal_commands import available

SALT = "stewardship-production-progress-v1"
# The page's own Retry control, signed without a time (``progress``).
PAGE_SALT = "stewardship-production-progress-page-v1"

COUNT_LABELS = (
    ("family_messages", _("Family message candidates")),
    ("daily_messages", _("Daily Admin messages created")),
    ("weekly_messages", _("Weekly Admin messages created")),
    ("coalesced_slots", _("Coalesced semantic slots")),
    ("active_families", _("Campaign Families when their groups were prepared")),
    ("eligible_families", _("Email-eligible Families when their groups were prepared")),
    (
        "no_email_families",
        _("Families without eligible email when their groups were prepared"),
    ),
)


def _current(caller, service, campaign_id, *, passive=True):
    """Authorize before reading any receipt; historical campaigns cannot retry.

    ``caller`` is an ``AdminCaller``, or the page's retry request, which
    ``principal`` converts.
    """
    actor = principal(caller, service, passive=passive)
    configuration = editable_configuration(service)
    if (
        configuration.current_campaign_id != campaign_id
        or configuration.mode != "production"
    ):
        raise PermissionError("Production progress belongs to the current campaign.")
    receipt = (
        ProductionConfirmation.objects.filter(request__campaign_id=campaign_id)
        .select_related("request__campaign__active_configuration")
        .latest("created_at")
    )
    return actor, receipt


def progress(caller, service, campaign_id):
    """Task success alone never clears the durable scheduled-mail preparation hold.

    ``caller`` is an ``AdminCaller``: the Production progress page reads
    through this one function. Each outcome row carries its stored
    ``key`` beside the page's label.
    """
    with work_transaction():
        actor, receipt = _current(caller, service, campaign_id)
        demand = ActivationCatchUpDemand.objects.filter(
            activation_id=receipt.activation_id
        ).first()
        task, ready, control = None, False, None
        outcomes = []
        if demand:
            ready = completed(demand)
            task = (
                TaskRun.objects.filter(root_id=demand.task_root_id)
                .order_by("-retry_sequence")
                .first()
            )
            actual = prepared_counts(
                demand, receipt.request.campaign.active_configuration_id
            )
            digests = digest_outcomes(demand)
            actual.update({key: value["actual"] for key, value in digests.items()})
            outcomes = [
                {
                    "key": key,
                    "label": label,
                    "preview": receipt.preview_counts[key],
                    "actual": actual[key],
                    "difference": actual[key] - receipt.preview_counts[key],
                    "complete": digests[key]["complete"] if key in digests else ready,
                }
                for key, label in COUNT_LABELS
            ]
            if task and task.state == "failed" and not ready and eligible(demand):
                control = signing.Signer(salt=PAGE_SALT).sign_object(
                    {
                        "actor": str(actor.identity),
                        "campaign": str(campaign_id),
                        "receipt": str(receipt.pk),
                        "demand": str(demand.pk),
                        "task": str(task.pk),
                        "version": task.version,
                    }
                )
        campaign = receipt.request.campaign
        # Confirming sends no invitation whose time is still ahead, so the page
        # says when it goes out (#4019), and that it waits while mail is paused
        # (#4146) or, once due, while its mail is still prepared (#4479).
        planned = (
            planned_invitation(
                campaign_id,
                _now(),
                paused_at=held_since(campaign),
                confirmed_at=demand.cutoff if demand and not ready else None,
            )
            if campaign.state in {"scheduled", "active"}
            else None
        )
        return {
            "campaign": campaign,
            "receipt": receipt,
            "demand": demand,
            "task": task,
            "complete": ready,
            "control": control,
            "outcomes": outcomes,
            "invitation_at": planned and planned["due_at"],
            "invitation_held": planned and planned["held"],
            "withdrawal_available": available(
                campaign, editable_configuration(service), _now()
            ),
        }


def retry_shown(request, service, campaign_id, *, control):
    """Retry the failed mail preparation the page's ``control`` names, once.

    A forged control is refused (``BadSignature``, a 400), and another
    sign-in's is a 403. When the control names the failure the page shows
    now, the owner's control is minted now and the preparation retried
    through ``retry``, which re-checks the Administrator, the campaign and
    the task version; read and retry share one work transaction, so the
    failure checked is the one retried. Otherwise it was already retried (a
    resend after a lost answer) or has moved on: nothing is done, and the
    page shows how it stands now. Returns whether a retry was asked for.
    ``request`` is the page's request.
    """
    if type(control) is not str or len(control) > 4096:
        raise signing.BadSignature("Invalid Production progress control.")
    binding = signing.Signer(salt=PAGE_SALT).unsign_object(control)
    if type(binding) is not dict:
        raise signing.BadSignature("Invalid Production progress control.")
    with work_transaction():
        actor = principal(request, service)
        if binding.get("actor") != str(actor.identity):
            raise PermissionError("Production retry belongs to another sign-in.")
        shown = progress(as_caller(request), service, campaign_id)
        if shown["control"] != control:
            return False
        retry(
            request,
            service,
            campaign_id,
            token=signing.dumps(binding | {"key": str(uuid4())}, salt=SALT),
        )
    return True


def retry(request, service, campaign_id, *, token):
    """Serialize retries with current lifecycle and exact persisted task ownership."""
    if type(token) is not str or len(token) > 4096:
        raise ValueError("Invalid Production progress control.")
    with work_transaction():
        binding = load_preview(
            token,
            salt=SALT,
            link=return_link(request),
            max_age=CONTROL_PREVIEW_MAX_AGE,
        )
        if (
            type(binding) is not dict
            or set(binding)
            != {"actor", "campaign", "receipt", "demand", "task", "version", "key"}
            or type(binding["version"]) is not int
            or binding["version"] < 1
            or any(
                type(value) is not str
                for key, value in binding.items()
                if key != "version"
            )
        ):
            raise ValueError("Invalid Production progress control.")
        actor, receipt = _current(request, service, campaign_id, passive=False)
        if (binding["actor"], binding["campaign"], binding["receipt"]) != (
            str(actor.identity),
            str(campaign_id),
            str(receipt.pk),
        ):
            raise PermissionError("Production retry belongs to another scope.")
        demand = ActivationCatchUpDemand.objects.get(
            pk=UUID(binding["demand"]), activation_id=receipt.activation_id
        )
        task = TaskRun.objects.get(
            pk=UUID(binding["task"]), root_id=demand.task_root_id
        )
        if task.version != binding["version"]:
            raise StaleRecordError("Preparation changed since the step was read.")

        def admit(action, status):
            """An identical retry replay also requires current authority and scope."""
            current, selected = _current(request, service, campaign_id)
            return (
                current.identity == actor.identity
                and selected.pk == receipt.pk
                and status.domain_request_id == demand.pk
                and status.root_id == demand.task_root_id
                and admit_catchup(action, status)
            )

        try:
            return retry_failed(
                run_id=task.pk,
                command_id=UUID(binding["key"]),
                actor_id=actor.identity,
                correlation_id=current_correlation(),
                admit=admit,
            )
        except TaskRetryConflict:
            raise StaleRecordError(
                "Preparation changed since the step was read."
            ) from None
