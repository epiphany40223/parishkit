"""Exact daily export commands of the Admin command line (ADM-11 PR 8h).

An exact export is the latest-data export of the current figures (once the
Participation page's form; since #1537 only this command requests one),
for when no complete generation is ready yet: the command freezes the current
inputs into an ``ExactExportRequest``, a background task calculates them and
then hands off to an ordinary export record (``ExactExportResolution``),
whose file the shared export page saves. ``export exact create`` is that
request, through the page's own service (``reports.exact_services``), for
the current campaign (reports are current-only until #145); it is command
only until the Administrator decides (#2780). Its status, Cancel and Retry
are the shared export page's (``report_export``), which ``pk-admin
get``/``post`` read and post: #2780 retired ``export exact status``,
``cancel`` and ``retry``.

The command admits as the page's form post did (recording activity, so a
full-scope session) and runs in the export lifecycle's command scope,
recording the service's own events and, only when it made the request,
``admin_cmd_export_exact_create``. Documents carry identifiers, states and
instants only.
"""

from dataclasses import dataclass
from uuid import UUID

from .admin_exports import (
    ACTIVE_STATES,
    CANCELLABLE_STATES,
    _admit,
    _change,
    _command_event,
    _command_scope,
    campaign_mutable,
)
from .admin_reads import NotAvailable, ReadModel, _recheck


@dataclass(frozen=True)
class ExactStatus(ReadModel):
    """One exact export as its status page shows it.

    ``state`` is the calculation's task state until the handoff, then the
    downstream export's (``ready``, ``expired`` and so on), or
    ``cancelled``. ``export_id`` is the handed-off export, for ``export
    fetch``; None before the handoff. ``changes_available`` is whether the
    page's buttons may act now, and ``can_cancel`` whether it offers Cancel.
    """

    id: UUID
    campaign_id: UUID
    report: str
    format: str
    population_scope: str
    created_at: str
    state: str
    export_id: UUID | None
    expires_at: str | None
    changes_available: bool
    can_cancel: bool

    @property
    def terminal(self):
        """Nothing left to wait for: handed off and settled, cancelled or failed."""
        if self.state in ACTIVE_STATES:
            return False
        return self.export_id is not None or self.state in {"cancelled", "failed"}


@dataclass(frozen=True)
class ExactChange(ReadModel):
    """What ``export exact create``, ``cancel`` or ``retry`` did.

    ``created`` is false for a repeat (a request key used before, or a
    request already cancelled), which changed nothing; ``exact`` is the
    request's state document afterwards.
    """

    created: bool
    request_key: UUID | None
    exact: dict


def exact_model(status, *, mutable):
    """The read model of ``exact_services.exact_export_status``'s result."""
    return ExactStatus(
        id=UUID(status["id"]),
        campaign_id=UUID(status["campaign_id"]),
        report=status["report"],
        format=status["format"],
        population_scope=status["population_scope"],
        created_at=status["created_at"],
        state=status["state"],
        export_id=UUID(status["export_id"]) if status["export_id"] else None,
        expires_at=status["expires_at"],
        changes_available=mutable,
        can_cancel=mutable and status["state"] in CANCELLABLE_STATES,
    )


def _exact_document(service, actor, request_id):
    """One latest-data request's state document, read in the caller's scope."""
    from .reports.exact_services import exact_export_status

    status = exact_export_status(service.store, actor.identity, request_id)
    mutable = campaign_mutable(UUID(status["campaign_id"]))
    return exact_model(status, mutable=mutable).to_document()


def create_exact(caller, service, *, scope, fmt, zone, request_key, context):
    """``export exact create``: the latest-data export (no page form, #1537).

    For the current campaign; no current campaign is ``not_available``, and
    no current inputs to freeze (no promoted source) is ``not_available``.
    The same key returns the original request (``created`` false); a key
    used for another request is ``invalid``, as the page's 409.
    """
    from .admin_reads import Unavailable
    from .admin_report_reads import _current
    from .audit.schemas import Action
    from .reports.exact_models import ExactExportRequest
    from .reports.exact_services import create_exact_export

    actor = _admit(caller, service, activity=True, ministry_jobs=False)
    context["request_id"] = str(request_key)
    try:
        campaign_id = _current()
    except (NotAvailable, Unavailable):
        _recheck(caller, service.store, actor)
        raise

    def step(written):
        """Request the exact export inside the work order, as the service does."""
        with _command_scope(caller, service, actor):
            repeat = ExactExportRequest.objects.filter(
                requester_id=actor.identity, request_key=request_key
            ).exists()
            job = create_exact_export(
                service.store,
                actor.identity,
                campaign_id=campaign_id,
                population_scope=scope,
                format=fmt,
                browser_timezone=zone,
                request_key=request_key,
            )
            if not repeat:
                _command_event(caller, actor, Action.ADMIN_CMD_EXPORT_EXACT_CREATE, job)
                written.append(True)
            document = _exact_document(service, actor, job.pk)
        return ExactChange(created=not repeat, request_key=request_key, exact=document)

    return _change(caller, service, actor, step, context=context)
