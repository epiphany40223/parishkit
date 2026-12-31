"""Administrator-only combined operational and audit log screen and export.

The reads themselves are request-free, in ``log_reads``; ``pk-admin
get``/``post`` read and export the screen itself (#2780 retired ``logs
list`` and ``logs export``).
"""

from datetime import UTC, datetime

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.accounts.limiting import LimiterUnavailable
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.accounts.role_refusal import SHARED_REFUSALS, require
from parishkit.stewardship.accounts.role_refusal import response as role_response
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import authenticated_admin
from parishkit.stewardship.jobs.ownership import database_now
from parishkit.stewardship.source.catalog_names import ministry_display_name
from parishkit.stewardship.source.ministry_catalog import catalog_names
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.web.contracts import MESSAGES, ErrorCode
from parishkit.stewardship.web.dates import UnknownZone, download_instant
from parishkit.stewardship.web.exports import (
    DEFAULT_EXPORT_FORMAT,
    download_headers,
    page_download,
)
from parishkit.stewardship.web.filter_errors import (
    FilterError,
    error_context,
    refused,
)
from parishkit.stewardship.web.refusals import only_reads, with_codes

from .log_reads import (
    EXPORT_FORMATS,
    bounded_read,
    export_body,
    export_choice,
    export_file_name,
    export_rows,
    load_page,
)
from .log_rows import (
    LINK_FIELDS,
    LogQuery,
    NothingShown,
    page_context,
)
from .schemas import Action, ActorKind, Outcome
from .services import record_action

UNAVAILABLE = (ConfigError, LimiterUnavailable, ObjectDoesNotExist)
# From and Through arrived without the browser's zone (a tab opened before
# #558, or a zone the server's catalog lacks); they are never read as UTC.
ZONE_MESSAGE = _(
    "The dates came without your computer's time zone. Return to the logs and "
    "apply the filters again; if this repeats, check your computer's time zone "
    "setting."
)
# The element each filter a refusal can be shown at is linked to from the
# error summary (#1332): for the Show choices, the first box, Debug.
FIELD_IDS = {
    "show": "log-show-debug",
    "actor": "log-actor",
    "correlation": "log-correlation",
    "campaign": "log-campaign",
    "subject": "log-subject",
    "start": "log-start",
    "end": "log-end",
}
# The message line each is described by: one for every filter, shown in
# the gate's reserved hint row below the filter bar, so the page reserves
# no extra line for a refusal only a hand-built request gets (UX
# conventions, Field errors). It shows one refusal at a time.
FIELD_LINES = dict.fromkeys(FIELD_IDS, "log-filters")
# A download ticked none of the six Show choices (#601); the page's gate
# normally keeps Apply unavailable, so this answers a bypassed or stale form.
NOTHING_MESSAGE = _(
    "Choose at least one kind of entry to show. Return to the logs and tick a "
    "level or Audit record before applying the filters."
)


def _error(code, status, *, query_string=False, message=None):
    """A fixed, accessible message with no submitted filter and no DB chrome.

    An unavailable database must not be queried again by the Admin navigation
    context processor while the error itself is rendered. Filter guidance is
    shown only when a filter value was the problem: a denied reader or an
    outage submitted nothing that could be corrected, and a query string is
    refused for where it was sent, not for what it said. A specific
    ``message`` (dates without a known zone, #558, or no kind of entry
    ticked, #601) replaces the closed one and the value guidance, since no
    value the reader typed was wrong.
    """
    response = HttpResponse(
        render_to_string(
            "stewardship/logs-error.html",
            {
                "message": message or MESSAGES[code],
                # Its notice's level (#3100): an outage a warning.
                "status": status,
                "invalid": code is ErrorCode.INVALID
                and not query_string
                and message is None,
                "query_string": query_string,
            },
        ),
        status=status,
    )
    response.stewardship_safe_error = True
    response["Cache-Control"] = "no-store"
    if status == 503:
        response["Retry-After"] = "5"
    # The refusal log's code for this page's own refusal (#1444).
    return with_codes(response, code.value)


def _principal(request, store, *, final=False):
    """Only an Administrator reads the logs; the final recheck renews nothing."""
    actor = authenticated_admin(
        request, store=store, activity=not final, read_only=final
    )
    return require(actor, Capability.SYSTEM_LOGS)


def choice_labels(names):
    """``(DUID, label)`` pairs in label order from ``{DUID: name}``.

    The label is the Ministry's name alone, never its DUID (#1123). Two
    Ministries with one name keep one label: the DUID only orders them.
    """
    return sorted(names.items(), key=lambda choice: (choice[1].casefold(), choice[0]))


def field_ids(query):
    """``FIELD_IDS`` for a refused ``query``: an audit-only Activity greys
    the level boxes, so the summary then links to Audit record instead."""
    if query.activity_audit_only:
        return FIELD_IDS | {"show": "log-show-audit"}
    return FIELD_IDS


def refusal_sizes(refusal):
    """The hint row's reserved size on a page refused at a field (#1332).

    The row keeps the height of the message shown, so its clearing on the
    reader's first edit moves nothing; an unrefused page reserves nothing
    beyond the hint's own line.
    """
    return {FIELD_LINES[refusal.field]: refusal.message}


def ministry_choices():
    """The promoted ParishSoft Ministries as ``(DUID, label)`` pairs, by label.

    The Ministry filter matches the DUID entries record, but staff choose a
    Ministry by its name and never see the DUID (#1123). With no promoted
    snapshot there is nothing to choose from.
    """
    current = SourceCurrent.objects.first()
    if current is None or current.snapshot_id is None:
        return []
    names = {
        duid: ministry_display_name(duid, raw)
        for duid, raw in catalog_names(current.snapshot_id).items()
    }
    return choice_labels(names)


@only_reads()
@require_http_methods(["GET", "POST"])
def logs(request):
    """Capture a bounded page, render outside the transaction, then recheck.

    The log only grows, so an ordinary snapshot is coherent and the shared work
    lock is not taken. Every view is itself audited, so it appears in the list
    the next time; that is expected, not a loop. Downloads are ``export_logs``.

    The page's own forms POST every filter. A GET (a bookmark, or a link the
    page offers) may carry only ``LINK_FIELDS`` (#536); one that carries an
    identifier, the snapshot or anything else is refused for where it was
    sent, without echoing it, and a POST never comes with a query string.

    Filters refused at a field (``FilterError``, #1332) draw the page again,
    answered 400, with the values sent in the filter form, the error at
    that field and the entries for no filters; the view is then audited
    denied, not succeeded.
    """
    refusal = None
    try:
        service = runtime()
        actor = _principal(request, service.store)
        linked = request.method == "GET"
        if request.GET and (not linked or set(request.GET) - LINK_FIELDS):
            return _error(ErrorCode.INVALID, 400, query_string=True)
        parameters = (request.GET if linked else request.POST).copy()
        parameters.pop("csrfmiddlewaretoken", None)
        try:
            query = LogQuery.parse(parameters)
        except FilterError as error:
            # Every structural rule was checked before a field's, so the
            # sort and size sent are ones the table accepts; the snapshot
            # and page start again, as for newly applied filters.
            refusal = error
            query = LogQuery(sort=error.query.sort, size=error.query.size)
        with bounded_read():
            configuration = SystemConfiguration.objects.first()
            if configuration is None or configuration.restore_review_required:
                return _error(ErrorCode.UNAVAILABLE, 503)
            through = query.snapshot or database_now()
            table, depth_limited = load_page(query, through=through, mark_related=True)
            ministries = ministry_choices()
        context = page_context(
            query,
            table,
            depth_limited=depth_limited,
            linked=linked and bool(request.GET),
            ministries=ministries,
            sent=refusal and refusal.query,
        )
        if refusal is not None:
            context |= error_context(refusal, field_ids(refusal.query), FIELD_LINES) | {
                "filter_sizes": refusal_sizes(refusal)
            }
        # A live end-date change's entries open its Change status (#2874),
        # which needs the configuration capability. Only Administrators read
        # System logs (Capability.SYSTEM_LOGS) and every one of them holds
        # it today, so this check is defence in depth, as System health's
        # actions check both: a reader without it is offered no link that
        # would be refused.
        context["open_changes"] = allows(actor, Capability.CONFIGURE)
        response = render(request, "stewardship/logs.html", context)
        with transaction.atomic():
            current = _principal(request, service.store, final=True)
            if current.identity != actor.identity:
                raise PermissionError("Log reader changed.")
            if SystemConfiguration.objects.filter(
                restore_review_required=True
            ).exists():
                return _error(ErrorCode.UNAVAILABLE, 503)
            record_action(
                Action.SYSTEM_LOGS_VIEWED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=current.identity,
                # A count only: never a filter, an identifier or an address.
                # A refused page was shown, but not for the filters sent.
                context={
                    "outcome": Outcome.SUCCEEDED if refusal is None else Outcome.DENIED,
                    "count": len(table.rows),
                },
            )
        response["Cache-Control"] = "no-store"
        return response if refusal is None else refused(response)
    except SHARED_REFUSALS as error:
        # A role that lacks the page, or an ended session: the shared
        # refusal (#1924, #2062), not this page's own error.
        return role_response(error)
    except PermissionError:
        return _error(ErrorCode.DENIED, 403)
    except DatabaseError:
        return _error(ErrorCode.UNAVAILABLE, 503)
    except UNAVAILABLE:
        return _error(ErrorCode.UNAVAILABLE, 503)
    except UnknownZone:
        return _error(ErrorCode.INVALID, 400, message=ZONE_MESSAGE)
    except ValueError:
        return _error(ErrorCode.INVALID, 400)


@page_download("system_logs")
@require_http_methods(["POST"])
def export_logs(request):
    """Download the filtered log, newest first, bounded to EXPORT_LIMIT entries.

    The same closed filters as the screen arrive in the CSRF POST body, plus a
    format (CSV, XLSX or JSON Lines) and a timezone: UTC or one supported timezone
    name, which the page offers from the browser's own zone. The filters'
    ``zone`` (where From and Through days fall) is separate from that display
    choice: it is always the browser zone the page applied. The page's
    snapshot, page, size and sort are ignored, so an export always starts from
    the newest matching entry. Like
    the screen, the export is rechecked after it is built and then audited with
    a count only.
    """
    try:
        service = runtime()
        actor = _principal(request, service.store)
        if request.GET:
            return _error(ErrorCode.INVALID, 400, query_string=True)
        parameters = request.POST.copy()
        parameters.pop("csrfmiddlewaretoken", None)
        fmt = parameters.pop("format", [DEFAULT_EXPORT_FORMAT])
        zone_name = parameters.pop("timezone", ["UTC"])
        for name in ("through", "page", "size", "sort"):
            parameters.pop(name, None)
        if len(fmt) != 1 or len(zone_name) != 1:
            raise ValueError("Invalid log export choice.")
        fmt, zone = export_choice(fmt[0], zone_name[0])
        query = LogQuery.parse(parameters)
        with bounded_read():
            configuration = SystemConfiguration.objects.first()
            if configuration is None or configuration.restore_review_required:
                return _error(ErrorCode.UNAVAILABLE, 503)
            rows = export_rows(query)
        # One instant names the file and dates its Report information,
        # truncated so its cell cannot round into the next second (#2453).
        now = download_instant(datetime.now(UTC))
        body = export_body(rows, fmt, zone, as_of=now)
        response = HttpResponse(
            body,
            headers=download_headers(
                export_file_name(fmt, now, len(rows)),
                content_type=EXPORT_FORMATS[fmt],
            ),
        )
        with transaction.atomic():
            current = _principal(request, service.store, final=True)
            if current.identity != actor.identity:
                raise PermissionError("Log reader changed.")
            record_action(
                Action.SYSTEM_LOGS_EXPORTED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=current.identity,
                context={"outcome": Outcome.SUCCEEDED, "count": len(rows)},
            )
        return response
    except SHARED_REFUSALS as error:
        # A role that lacks the page, or an ended session: the shared
        # refusal (#1924, #2062), not this page's own error.
        return role_response(error)
    except PermissionError:
        return _error(ErrorCode.DENIED, 403)
    except DatabaseError:
        return _error(ErrorCode.UNAVAILABLE, 503)
    except UNAVAILABLE:
        return _error(ErrorCode.UNAVAILABLE, 503)
    except UnknownZone:
        return _error(ErrorCode.INVALID, 400, message=ZONE_MESSAGE)
    except NothingShown:
        return _error(ErrorCode.INVALID, 400, message=NOTHING_MESSAGE)
    except ValueError:
        return _error(ErrorCode.INVALID, 400)
