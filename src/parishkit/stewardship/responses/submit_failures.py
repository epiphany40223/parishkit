"""Record a Family's submit that ended in an internal error (#3317).

The background-processing specification, "A Family's submit that failed".
``record_submit_failure`` runs once the failed submit's own transaction has
rolled back. It always writes one ERROR ``family_submit_failed`` line in the
process log, and, when the Family is known, one durable CRITICAL entry, which
the critical-problems banner and System health show and the operational
collector opens the ``family_submit_failed`` incident from.

A Family has one durable entry while its failure is current
(``system_health.CURRENT_SUBMIT_FAILURES``), however often it tries, so no
Family can flood the log, the incident or Slack. An advisory lock for the
Family makes that exact when two submits fail at once.

A response kept without its Ministry changes (#3307,
``ministry_requests.change_ministry_requests``) is recorded the same way, after
its commit, under ``MINISTRY_ROUTE``, which is how the pages and System logs know
that the rest was saved. It and a submit that failed whole are two entries.

Neither record holds an answer, a name, an address or the error's own text:
only the route, the error's category, class and SQLSTATE, the Family DUID and
the mode. Recording never raises, so the Family's answer and the first error
stay as they were, and it asks nothing of a database that is not available.
"""

import logging
from math import ceil
from time import monotonic

from django.db import connection, transaction
from django.http import UnreadablePostError

from parishkit.stewardship.audit.schemas import ContextKind
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.observability import (
    Event,
    class_name_of,
    emit,
    emit_failure,
    failure_kind_of,
    is_class_name,
)
from parishkit.stewardship.runtime_database import database_not_ready
from parishkit.stewardship.system_health import (
    CURRENT_SUBMIT_FAILURES,
    SUBMIT_FAILURE_ROUTE,
    submit_failure_params,
)

from .inputs import MemberSourceUnavailable

ROUTE = "family:submit"
MINISTRY_ROUTE = "family:submit:ministry"
# The durable write's own limits, as ``audit.refusals`` has them.
STATEMENT_SECONDS = 2
LOCK_SECONDS = 1
# The advisory lock namespace: the next free key in the 7362xx sequence
# (736249 is audit.refusals); the second key is the Family DUID.
LOCK_NAMESPACE = 736250
# Not recorded here: a Member's data the form cannot use has its own entry
# (``diagnostics``), and a browser that went away while sending its answers is
# no fault of the system's.
NOT_RECORDED = (MemberSourceUnavailable, UnreadablePostError)


def record_submit_failure(request, error, *, route=ROUTE):
    """Log one failed submit, or its failed Ministry part, and open its incident;
    never raise.

    Whether a current entry stands for it, so that Administrators are told: the
    line in the process log alone tells nobody in the parish.
    """
    try:
        if isinstance(error, NOT_RECORDED):
            return False
        facts = _facts(request, error) | {"route": route}
        emit_failure(
            error, event=Event.FAMILY_SUBMIT_FAILED, name_class=True, submit=facts
        )
    except Exception as failed:
        _failed(failed, 0)
        return False
    if "family_duid" not in facts or "mode" not in facts:
        return False
    started = monotonic()
    try:
        _record(facts, error)
    except Exception as failed:
        _failed(failed, monotonic() - started)
        return False
    return True


def _facts(request, error):
    """The failure's closed facts: the route, SQLSTATE, Family DUID and mode.

    The Family and mode are the admitted session's. They are left out when
    the submit failed before its Family was admitted, or when the database
    cannot be asked.
    """
    cause = error.__cause__ or error
    facts = {"route": ROUTE}
    state = getattr(cause, "sqlstate", None)
    if type(state) is str:
        facts["sqlstate"] = state
    session = getattr(request, "family_session", None)
    if session is None:
        return facts
    facts["mode"] = session.mode
    # A database that is down is not asked again, so the Family's answer is
    # not held up by another connection attempt.
    if not database_not_ready(cause) and not connection.in_atomic_block:
        started = monotonic()
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                _limit(cursor)
                duid = (
                    FamilyCampaign.objects.filter(pk=session.family_id)
                    .values_list("family_duid", flat=True)
                    .first()
                )
        except Exception as failed:
            # The line still goes out, without the Family.
            _failed(failed, monotonic() - started)
        else:
            if duid is not None:
                facts["family_duid"] = duid
    return facts


def _limit(cursor):
    """Bound this transaction's statements and lock waits."""
    cursor.execute(f"SET LOCAL statement_timeout='{STATEMENT_SECONDS}s'")
    cursor.execute(f"SET LOCAL lock_timeout='{LOCK_SECONDS}s'")


def _record(facts, error):
    """Write the Family's durable entry unless one of its route is already current."""
    name = class_name_of(error)
    context = {**facts, "failure_kind": failure_kind_of(error)}
    if is_class_name(name):
        context["error_class"] = name
    with transaction.atomic(), connection.cursor() as cursor:
        _limit(cursor)
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s,%s)",
            [LOCK_NAMESPACE, facts["family_duid"]],
        )
        cursor.execute(
            f"SELECT EXISTS(SELECT 1 FROM {CURRENT_SUBMIT_FAILURES} c "
            "WHERE c.family_duid=%(duid)s AND c.mode=%(mode)s "
            f"AND {SUBMIT_FAILURE_ROUTE}=%(route)s)",
            {
                **submit_failure_params(),
                "duid": facts["family_duid"],
                "mode": facts["mode"],
                "route": facts["route"],
            },
        )
        if cursor.fetchone()[0]:
            return
        operational(
            Event.FAMILY_SUBMIT_FAILED,
            level="CRITICAL",
            schema=ContextKind.FAMILY_SUBMIT,
            context=context,
        )


def _failed(error, elapsed):
    """Log why the failure could not be recorded in full; never raise.

    A stop by this module's own limits names the limit and the elapsed
    seconds, in the process log only, as ``audit.refusals`` does.
    """
    # Deferred, as in audit.refusals: jobs.broker imports Celery.
    from parishkit.stewardship.jobs.broker import sql_timeout_kind

    try:
        kind = sql_timeout_kind(error)
        if kind in {"statement_timeout", "lock_timeout"}:
            emit(
                Event.TASK_TIMED_OUT,
                level=logging.WARNING,
                timeout="submit_log_write",
                limit_seconds=(
                    STATEMENT_SECONDS if kind == "statement_timeout" else LOCK_SECONDS
                ),
                elapsed_seconds=max(1, ceil(elapsed)),
            )
            return
        emit_failure(error, event=Event.FAMILY_SUBMIT_FAILED, level=logging.WARNING)
    except Exception:  # noqa: S110 -- nothing is left to report it with.
        pass
