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
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status, enqueue

from .report_email_models import ReportEmailManualRequest
from .report_email_ownership import TASK_TYPE, refuse_during_go_live

GOING_LIVE = _("Go-live is in progress, so this report email was not sent.")


def request_send_now(
    store,
    user_id,
    campaign_id,
    definition_id,
    revision_id,
    *,
    command_id,
    configuration_id,
):
    """Record one actor-bound Send now and allocate its preparation's task.

    ``revision_id`` is the report revision the confirmation named; a
    changed report refuses the request in the database as stale. A new
    request is refused while go-live is in progress
    (``refuse_during_go_live``).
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
