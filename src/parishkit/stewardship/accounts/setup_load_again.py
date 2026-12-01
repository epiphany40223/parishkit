"""Finishing setup's Load again for a failed final parish data load (#2506).

A final load that fails for good is often passing (records edited in
ParishSoft while the load paged through them), so the failed step offers
Load again: an explicit retry of the load's newest failed run in its own
task chain, for the same frozen setup (admin-portal spec "A final load that
fails"). The setup's own Administrator asks for it on the sign-in that
started setup, and the worker then runs it exactly as it ran the first
final load. Setup stays frozen; nothing here edits it.

``offer`` says whether the page may offer Load again for the run it shows,
and ``load_again`` queues the retry. Both repeat what SQL checks
(``stewardship_setup_final_retry_v1``, frozen file 0205): the button is
available only when the server would accept it.
"""

from django.db import connection

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import TaskRetryConflict
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.source.setup_final_scope import require_prepared_setup
from parishkit.stewardship.source.setup_final_tasks import (
    MAX_MANUAL_RETRIES,
    TASK_TYPE,
    retry_finalization,
)
from parishkit.stewardship.storage import StaleRecordError

from .sessions import database_now
from .setup_cancellation import _owned
from .setup_finishing import LOAD_AGAIN_CHANGED, LOAD_AGAIN_LIMIT, LOAD_AGAIN_READY
from .setup_install_models import SetupPreparationReceipt
from .setup_policy import SetupState
from .setup_staging import _expiry


def admitted(run):
    """Whether SQL would let the web login retry ``run`` now (frozen file 0205).

    ``run`` is a final load's newest run with its ``id``, ``root_id``,
    ``retry_sequence`` and ``initiated_by_id``: the predicate is asked
    about the retry that would follow it.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_setup_final_retry_v1(%s, %s, %s, %s)",
            [
                run["root_id"],
                run["id"],
                run["retry_sequence"] + 1,
                run["initiated_by_id"],
            ],
        )
        return cursor.fetchone() == (True,)


def offer(store, preparation_id, run):
    """Whether Finishing setup offers Load again for the final load ``run``.

    None unless ``run`` (the newest run of the final load, as
    ``finalization_status`` reads it) failed for good. Otherwise
    ``LOAD_AGAIN_LIMIT`` once it is the last run the limit allows,
    ``LOAD_AGAIN_CHANGED`` when Python's scope check or SQL's predicate
    refuses it for any other cause (its words fit them all), and
    ``LOAD_AGAIN_READY`` when Load again would be accepted. Runs inside the
    status read's work transaction.
    """
    if run["state"] != "failed":
        return None
    if run["retry_sequence"] >= MAX_MANUAL_RETRIES:
        return LOAD_AGAIN_LIMIT
    try:
        require_prepared_setup(store, preparation_id)
    except (PermissionError, LookupError, ConfigError):
        return LOAD_AGAIN_CHANGED
    return LOAD_AGAIN_READY if admitted(run) else LOAD_AGAIN_CHANGED


def load_again(request, service, attempt_id, *, task_id, request_key):
    """Queue Load again for the final load run ``task_id``; return its status.

    Only for the attempt's own Administrator on its original live sign-in
    (``_owned``, recording the request as activity), while setup is frozen
    and the run is a final load of its preparation (else ``LookupError``).
    A run that is no longer the chain's newest failed run, or a request key
    already used for another run of the chain, is out of date
    (``StaleRecordError``, the page's 409). A changed setup, or a retry past
    the limit, is refused (``PermissionError``). The same key again for the
    same run returns the retry it queued. The retry's task history and audit
    event name the Administrator; nothing records the key.
    """
    with work_transaction():
        actor, attempt = _owned(request, service, attempt_id, activity=True)
        if (
            attempt.state != SetupState.FROZEN
            or _expiry(attempt, database_now()) is not None
        ):
            raise PermissionError("Setup cannot load its parish data again now.")
        prepared = SetupPreparationReceipt.objects.filter(
            readiness__intent__attempt=attempt
        ).first()
        run = (
            None
            if prepared is None
            else TaskRun.objects.filter(
                pk=task_id, task_type=TASK_TYPE, domain_request_id=prepared.pk
            )
            .values("root_id")
            .first()
        )
        if run is None:
            raise LookupError("This final load is unavailable.")
        # A key binds one retry of one run, as on the Background work page:
        # used for another run of the chain, the page that sent it is old.
        if (
            TaskRun.objects.filter(root_id=run["root_id"], retry_command_id=request_key)
            .exclude(parent_id=task_id)
            .exists()
        ):
            raise StaleRecordError("This page is out of date.")
        try:
            return retry_finalization(
                service.store,
                task_id,
                request_key=request_key,
                actor_id=actor.identity,
                correlation_id=current_correlation(),
            )
        except TaskRetryConflict:
            raise StaleRecordError("The final load is no longer retryable.") from None
