"""Explicit Admin retries retain the same preparation or metadata-finalizer root.

A report send's (#1786) preparation or its metadata finalizer; the Daily and
Weekly digests', which report emails replaced, are all settled.
"""

from uuid import UUID

from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.delivery_admin import authorize
from parishkit.stewardship.jobs.delivery_reads import overtaken_change
from parishkit.stewardship.jobs.delivery_resolution import refuse_overtaking
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status, retry_failed
from parishkit.stewardship.storage import StaleRecordError

from .report_email_cohort import losing_recipients
from .report_email_finalization import TASK_TYPE as FINALIZE
from .report_email_finalization import admit_finalization
from .report_email_manual import refuse_removed
from .report_email_models import ReportEmailManualRequest, ReportEmailPreparation
from .report_email_ownership import TASK_TYPE as PREPARE
from .report_email_tasks import admit_report

TASK_TYPES = (PREPARE, FINALIZE)
_ADMISSION = {PREPARE: admit_report, FINALIZE: admit_finalization}


def _let_go(preparation):
    """Whether the emails that a retry of ``preparation`` makes go out at once.

    Not while live mail is paused: they are held, and the resume waits for the
    change. It also waits for the report, so the retry must stay possible then.
    """
    return (
        preparation.mode != "production"
        or not Campaign.objects.filter(
            pk=preparation.campaign_id, delivery_paused=True
        ).exists()
    )


def _sent_by_hand(preparation):
    """Whether ``preparation`` is a Send now's; the two share their id."""
    return ReportEmailManualRequest.objects.filter(pk=preparation.pk).exists()


def retry_waits(task_id, reader_id):
    """What a retry waits for, as ``_refuse_waiting`` refuses it, for its page (#4129):
    the ``MailWait`` of the change that it would go out without, or None, and whether
    a change takes a recipient out of the Send now that failed."""
    row = ReportEmailPreparation.objects.get(
        pk=TaskRun.objects.values_list("domain_request_id", flat=True).get(pk=task_id)
    )
    change = overtaken_change(row.campaign_id, reader_id) if _let_go(row) else None
    return change, _sent_by_hand(row) and str(row.definition_id) in losing_recipients()


def _refuse_waiting(preparation_id, despite):
    """Refuse a retry that would make the report without a waiting change, or a
    Send now that would reach a recipient who was removed."""
    row = ReportEmailPreparation.objects.get(pk=preparation_id)
    if _let_go(row):
        refuse_overtaking(row.campaign_id, despite)
    if _sent_by_hand(row):
        refuse_removed(row.definition_id)


def retry_report(store, user_id, task_id, *, command_id, despite=None):
    """Retry the selected latest failed run, rechecking authority even on replay.

    A preparation waits for a change to the campaign's email, but for the overdue
    one ``despite`` that the page warned of (#4129). The finalizer only records what
    was already delivered, so it never does.
    """
    if any(not isinstance(value, UUID) for value in (user_id, task_id, command_id)):
        raise ValueError("Report retries require canonical identities.")
    with work_transaction():
        authorize(store, user_id)
        task = TaskRun.objects.get(pk=task_id, task_type__in=TASK_TYPES)
        runs = TaskRun.objects.filter(root_id=task.root_id)
        previous = runs.filter(retry_command_id=command_id).first()
        if previous is not None:
            if previous.parent_id != task_id:
                raise StaleRecordError("Report retry command selects a different run.")
            if previous.initiated_by_id != user_id:
                raise ValueError("Report retry command is already bound.")
            return _status(previous)
        if runs.order_by("-retry_sequence").first().pk != task_id:
            raise StaleRecordError("This report task has a newer execution.")
        if task.task_type == PREPARE and task.state == "failed":
            _refuse_waiting(task.domain_request_id, despite)
        return retry_failed(
            run_id=task_id,
            command_id=command_id,
            actor_id=user_id,
            correlation_id=command_id,
            admit=_ADMISSION[task.task_type],
        )
