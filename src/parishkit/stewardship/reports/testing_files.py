"""What a file of Testing answers says, and the marker its export carries (#3151).

While the site is in Testing mode every export works, and holds the current
rehearsal's answers (the answers that count now). Such a file must never be
taken for a real one, so its name says ``testing`` and the file says it was
made in Testing mode, in a "Testing mode" row: the CSV's first row, or the
last of the header rows above the table in a report whose CSV has them
(Financial stewardship, the Response dashboard); the same place above a
queued XLSX's table, and every XLSX's "Report information" sheet; and the
footer of every PDF page (``PdfFrame.note``). A Production file says nothing
and is exactly as before.

A stored export (a queued one) also carries the rehearsal in its request's
and its capture's parameters (``marker``): the capture reads that
rehearsal's answers, its pages and download are refused once the rehearsal
no longer counts (``admit``), and go-live finds and deletes the export by it
(``campaigns/cleanup_catalog.py``, frozen migration 0237).
"""

from uuid import UUID

from django.utils.translation import gettext_lazy as _

# The report detail's name: ``PdfFrame.for_document`` draws the detail of
# this name in every page's footer, as a directory export's note on codes.
DETAIL = "Testing mode"
NOTE = (
    "Testing answers: this file was made from a Testing rehearsal. Going live "
    "deletes these answers, so never use them as real ones."
)
# The page's answer to an export or download whose rehearsal ended.
ENDED = _(
    "The Testing rehearsal this export was made from has ended, so it can no "
    "longer be downloaded. Open the report and export it again."
)


class RehearsalEnded(PermissionError):
    """A stored Testing export whose rehearsal no longer counts (a 409).

    Raised only after its reader was authorized, so the message discloses
    nothing to anyone else; a caller that does not know it still refuses.
    """


def is_testing(scope):
    """Whether ``scope`` (a ``ResponseScope`` or None) is a rehearsal's."""
    return scope is not None and scope.mode == "testing"


def details(testing):
    """The report detail a Testing file adds, or none for a Production one."""
    return ((DETAIL, NOTE),) if testing else ()


def note(testing):
    """The PDF footer's Testing line (``PdfFrame.note``), or an empty one."""
    return NOTE if testing else ""


def marked_csv(body, testing):
    """A CSV's bytes, opened in Testing by the "Testing mode" row and a blank."""
    if not testing:
        return body
    return f'{DETAIL},"{NOTE}"\r\n\r\n'.encode() + body


def download_name(stem, stamp, fmt, testing):
    """An on-request download's file name: ``stem-[testing-]stamp.fmt``."""
    return f"{stem}-{'testing-' if testing else ''}{stamp}.{fmt}"


def audit_mode(scope):
    """What a file's audit entry adds: the mode, for a Testing file only."""
    return {"report_mode": "testing"} if is_testing(scope) else {}


def marker(scope):
    """What a stored export's parameters add: nothing for live answers."""
    if not is_testing(scope):
        return {}
    return {"mode": "testing", "epoch": str(scope.rehearsal_epoch_id)}


def made_in_testing(parameters):
    """Whether a stored export's parameters say it holds a rehearsal's answers."""
    return (parameters or {}).get("mode") == "testing"


def rehearsal_of(parameters):
    """The rehearsal a stored export's parameters name, or None (Production).

    A Timeline's capture names it ``rehearsal_epoch_id`` (migration 0063).
    """
    if not made_in_testing(parameters):
        return None
    return UUID(parameters.get("epoch") or parameters["rehearsal_epoch_id"])


def require_scope(campaign_id, scope):
    """Refuse a new Testing export whose rehearsal no longer counts (a 409).

    Called inside the export's campaign lock, which go-live takes too, with
    the scope the view chose (and checked against the page's) before it.
    """
    from .directories import NoRehearsal
    from .response_dashboard import counted_now

    if is_testing(scope) and counted_now(campaign_id) != scope:
        raise NoRehearsal("That Testing rehearsal is not active.")


def admit(request):
    """Refuse a stored Testing export once its rehearsal no longer counts."""
    from .response_dashboard import rehearsal_epoch

    epoch = rehearsal_of(request.parameters)
    if epoch is not None and rehearsal_epoch(request.campaign_id) != epoch:
        raise RehearsalEnded("This export's Testing rehearsal has ended.")


def unfinished_exports(campaign_id):
    """The task runs still making a file of Testing answers (a queryset).

    Start go-live cancels their exports (``export_services.
    cancel_testing_exports``) and the cleanup ends the runs before it deletes
    the requests they need. A failed or finished run never runs again by
    itself, and Retry is refused once go-live begins.
    """
    from .export_models import ExportRequest

    return _unfinished(
        "report_export",
        ExportRequest.objects.filter(
            campaign_id=campaign_id, parameters__mode="testing"
        ),
    )


def removing_files(campaign_id):
    """Whether an ended Testing export's file is being removed right now.

    Start go-live waits for that: the task needs the attempt that cleanup
    would delete, and can't end once the go-live gate is closed. It always
    ends by itself, after five tries a minute apart at most.
    """
    from .export_models import ExportAttempt

    return _unfinished(
        "report_export_cleanup",
        ExportAttempt.objects.filter(
            request__campaign_id=campaign_id, request__parameters__mode="testing"
        ),
    ).exists()


def _unfinished(task_type, records):
    """The runs of ``task_type`` that work on ``records`` and have not ended."""
    from parishkit.stewardship.jobs.models import TaskRun

    return TaskRun.objects.filter(
        task_type=task_type, domain_request_id__in=records.values("pk")
    ).exclude(state__in=("succeeded", "failed", "cancelled"))
