"""The Logs and Audit pages' reads that are not pages: exports and the tail.

* ``/logs/export.csv``, ``/logs/export.jsonl``, ``/audit/export.csv`` and
  ``/audit/export.jsonl`` stream the records the filters in the query
  string match (``query.Filters``), newest first.
* ``/logs/tail.json?after=ID&<filters>`` answers the records after ``ID``,
  oldest first, at most ``query.TAIL_LIMIT``, for the Logs page's "Newer
  records".

All are GETs behind Sync's sign-in (``inplace.LoginRequiredMiddleware``:
a script request without a session gets 401 ``signed_out``, a browser is
sent to sign in) and are served during maintenance, like every read. Every
answer is ``no-store``. Filters that cannot be used (a bad value, search
text with an unclosed quote, or a search SQLite refuses) get 400 with the
plain-language messages: JSON for a script request and the tail, a page in
Sync's frame for the browser (UI-R-003).

**The export's audit record** (``logs.exported``, ``audit.exported``) is
written before the first byte is sent, with the format, the filters
(``Filters.to_query()``, never content) and the number of records. The
count is read first (``query.export``), and the export holds exactly the
records counted (less any retention deletes meanwhile), so one record says
everything, and an export that fails part-way is still on record. An
``audit.exported`` export leaves out its own record (it is newer).

Logging spec, Search and export.
"""

from zoneinfo import ZoneInfo

from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from parishkit.sync import audit, inplace
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.core.settings_page import me
from parishkit.sync.core.shell import previous_page

from . import export as exports
from . import query


def refuse(request, errors: dict[str, str], *, script: bool = False):
    """Answer 400 for filters in error, in words the person can act on.

    JSON (``error``, the first ``message`` and every field's ``fields``)
    for a script request or when ``script``; otherwise a page in Sync's
    frame listing them.
    """
    if script or inplace.is_script_request(request):
        return JsonResponse(
            {
                "error": "bad_filters",
                "message": next(iter(errors.values())),
                "fields": errors,
            },
            status=400,
        )
    return render(
        request,
        "sync/filters_refused.html",
        {
            "title": "The filters weren't applied",
            "problems": list(errors.values()),
            "back": previous_page(request),
        },
        status=400,
    )


@never_cache
@require_safe
def export(request, kind: str, fmt: str):
    """Stream ``kind``'s filtered records as ``fmt`` (``csv`` or ``jsonl``).

    The rows are read in chunks of ``query.CHUNK``, one short read each,
    while the response is sent (see ``query.export``). The filename has
    the parish's date, such as ``sync-logs-2026-11-30.csv``.
    """
    filters = query.Filters.from_query(request.GET, kind=kind)
    if filters.errors:
        return refuse(request, filters.errors)
    try:
        count, chunks = query.export(filters)
    except query.SearchFailed as error:
        return refuse(request, {"q": str(error)})
    mine = me(request)
    audit.record(
        f"{kind}.exported",
        actor=mine.address if mine else "",
        details={"format": fmt, "filters": filters.to_query(), "records": count},
    )
    response = StreamingHttpResponse(
        exports.lines(kind, fmt, chunks), content_type=exports.FORMATS[fmt]
    )
    day = timezone.localdate(timezone=ZoneInfo(CoreSettings.load().zone))
    response["Content-Disposition"] = (
        f'attachment; filename="{exports.filename(kind, fmt, day)}"'
    )
    return response


@never_cache
@require_safe
def tail(request):
    """The log records after ``after`` that the filters match, as JSON.

    ``{"records": [...], "last": ID, "more": bool}``: ``records`` oldest
    first (``query.as_dict``), ``last`` the ``id`` to ask after next time
    (``after`` itself when nothing is new), and ``more`` whether more than
    ``query.TAIL_LIMIT`` were waiting.
    """
    filters = query.Filters.from_query(request.GET, kind=query.LOGS)
    after = request.GET.get("after", "")
    errors = dict(filters.errors)
    if not (after.isascii() and after.isdigit() and len(after) < 19):
        errors["after"] = "Reload the page to see the newest records."
    if errors:
        return refuse(request, errors, script=True)
    after_id = int(after)
    try:
        rows = query.tail(filters, after_id, query.TAIL_LIMIT + 1)
    except query.SearchFailed as error:
        return refuse(request, {"q": str(error)}, script=True)
    shown = rows[: query.TAIL_LIMIT]
    return JsonResponse(
        {
            "records": [query.as_dict(query.LOGS, row) for row in shown],
            "last": shown[-1].id if shown else after_id,
            "more": len(rows) > query.TAIL_LIMIT,
        }
    )
