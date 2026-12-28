"""Send now: one Administrator's explicit send of a report email (#1786).

The report-emails spec's Send now: the Report emails page's row action
(``report_email_views.report_email_send_now``) records one request, keyed
by its command id; its database guard checks the report's current
revision and that no other send of it is open, and allocates the manual
occurrence and its preparation together, so replaying the command
returns the same send.
"""

from uuid import UUID

from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.delivery_admin import authorize
from parishkit.stewardship.jobs.delivery_resolution import (
    ChangePending,
    refuse_overtaking,
)
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status, enqueue

from .report_email_cohort import losing_recipients
from .report_email_models import ReportEmailManualRequest
from .report_email_ownership import TASK_TYPE, refuse_during_go_live

GOING_LIVE = _("Go-live is in progress, so this report email was not sent.")

RECIPIENT_REMOVED_TEXT = _(
    "A change that deletes this report or takes a recipient out of it is waiting to "
    "be applied, and the report would still go out as it was. Wait until the change "
    "is applied, then try again. If it still waits after 20 minutes, ask the server "
    "operator why."
)


def refuse_removed(definition_id):
    """Refuse to send the report by hand while a change that takes one of its
    recipients away is not applied, however old it is: that person must not get it,
    and nothing can call the email back (#4129)."""
    if str(definition_id) in losing_recipients():
        raise ChangePending(text=RECIPIENT_REMOVED_TEXT)


def request_send_now(
    store,
    user_id,
    campaign_id,
    definition_id,
    revision_id,
    *,
    command_id,
    configuration_id,
    despite=None,
):
    """Record one actor-bound Send now and allocate its preparation's task.

    ``revision_id`` is the report revision the confirmation named; a
    changed report refuses the request in the database as stale. A new
    request is refused while go-live is in progress
    (``refuse_during_go_live``), and while a change to the campaign's email waits,
    but for the overdue one ``despite`` that the page warned of
    (``refuse_overtaking``, ``refuse_removed``, #4129).
    """
    identities = (
        user_id,
        campaign_id,
        definition_id,
        revision_id,
        command_id,
        configuration_id,
    )
    if any(not isinstance(value, UUID) for value in identities):
        raise ValueError("Send now requires canonical identities.")
    with work_transaction():
        authorize(store, user_id)
        previous = ReportEmailManualRequest.objects.filter(pk=command_id).first()
        if previous is not None:
            if (
                previous.actor_id,
                previous.campaign_id,
                previous.definition_id,
                previous.revision_id,
                previous.configuration_id,
            ) != (user_id, campaign_id, definition_id, revision_id, configuration_id):
                raise ValueError("Send now command is already bound.")
            return _status(TaskRun.objects.get(pk=previous.task_id))
        refuse_during_go_live(campaign_id, GOING_LIVE)
        refuse_overtaking(campaign_id, despite)
        refuse_removed(definition_id)
        task = enqueue(
            task_type=TASK_TYPE,
            domain_request_id=command_id,
            actor_id=user_id,
            correlation_id=command_id,
            idempotency_key=command_id,
            admit=lambda *args: True,
        )
        ReportEmailManualRequest.objects.create(
            id=command_id,
            campaign_id=campaign_id,
            definition_id=definition_id,
            revision_id=revision_id,
            configuration_id=configuration_id,
            task_id=task.run_id,
            actor_id=user_id,
            correlation_id=command_id,
        )
        return task
