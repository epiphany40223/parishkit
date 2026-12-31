"""Memberships to renew: the page and its download (#3361).

``renewals`` finds the rows; this module admits the reader, reads under the
interactive campaign read guard, audits and renders. Administrators and
Staff may open it (``CAMPAIGN_REPORT``, as Limitations); a Ministry leader
may not, since the rows span every Ministry and are read without the
database's Ministry scope. The filters are closed choices that name
nobody, so the page is an ordinary GET table whose filters, sort and page
travel in its address and change in place (``ui-v1.js``); the download is a
POST of the same choices, rendered in memory as the Limitations download is.

The page reads the answers that count now (#3151): a Testing rehearsal's
while the site is in Testing mode, under the shared Testing answers notice,
which sits inside the table region so an in-place redraw carries it.

The page also says how many other memberships end, and offers them as a file
of their own (``unlisted_memberships``, #4462): the same download with ``list``
posted, and none of the filters.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_POST, require_safe

from parishkit.stewardship.accounts.authentication import denial, runtime
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.accounts.role_refusal import require
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import (
    authenticated_admin,
    automatic_read,
    database_now,
)
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.observability import Event, debug_swallowed, emit_failure
from parishkit.stewardship.schema_primitives import timezone_names
from parishkit.stewardship.source.snapshot_names import current_snapshot
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import dates, drawn_answers, pdf_deadline
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.exports import (
    DEFAULT_EXPORT_FORMAT,
    download_headers,
    page_download,
)
from parishkit.stewardship.web.refusals import with_status_code
from parishkit.stewardship.web.responses import campaign_response
from parishkit.stewardship.web.tables import paginate, table_parameters

from . import testing_files
from . import unlisted_memberships as unlisted
from .export_views import SAFE_FAILURES
from .family_links import link_families
from .read_admission import admit_report_read
from .refused_refresh import refused_refresh_context
from .renewals import (
    KEPT,
    SORTING,
    Reading,
    RenewalQuery,
    choose,
    filter_words,
    page_context,
    read_rows,
    renewals_csv,
    renewals_pdf,
    renewals_xlsx,
)
from .response_dashboard import counted_now

TEMPLATE = "stewardship/memberships-to-renew.html"
ERROR_TEMPLATE = "stewardship/memberships-to-renew-error.html"
FILTERS = frozenset({"status", "ministry"})
FORMATS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
# What the download's form posts: the page's filters and sort, the format,
# and the browser's zone (an older tab may post an explicit one). ``list`` asks
# for the memberships that aren't on the list instead.
EXPORT_FIELDS = FILTERS | {
    "csrfmiddlewaretoken",
    "list",
    "sort",
    "format",
    "browser_timezone",
    "timezone",
}
UNLISTED = "unlisted"


def _principal(request, store, *, read_only=False, export=False):
    """Administrators and Staff, freshly checked; never a Ministry leader."""
    principal = authenticated_admin(
        request,
        store=store,
        activity=not read_only and not automatic_read(request),
        read_only=read_only,
    )
    require(principal, Capability.CAMPAIGN_REPORT)
    if export and not allows(principal, Capability.REPORT_EXPORT):
        raise PermissionError("Memberships to renew downloads are unavailable.")
    return principal


def _error(status):
    """No filter or exception values, and a way back to the report."""
    debug_swallowed("memberships to renew refused")
    response = HttpResponse(
        render_to_string(ERROR_TEMPLATE, {"status": status}),
        status=status,
        headers={"Cache-Control": "no-store"},
    )
    response.stewardship_safe_error = True
    if status == 503:
        response["Retry-After"] = "5"
    return with_status_code(response)


def _audit(action, principal, campaign_id, outcome, context):
    """Record the read with its count and closed choices, never a name."""
    with transaction.atomic():
        system = SystemConfiguration.objects.select_related(
            "active_configuration__parish"
        ).get()
        record_action(
            action,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=principal.identity,
            subject_id=campaign_id,
            parish_id=system.active_configuration.parish.pk,
            campaign_id=campaign_id,
            context={"outcome": outcome} | context,
        )


def _choices(request, export):
    """The request's filters, table choices and, for a download, its file.

    Returns ``(query, paging, extra)``. Anything the page does not offer is
    a ValueError, the page's 400.
    """
    if export:
        if request.GET:
            raise ValueError("The download takes its form only.")
        values = filters(request.POST, allowed=EXPORT_FIELDS)
        fmt = values.get("format", DEFAULT_EXPORT_FORMAT)
        zone = dates.download_zone(
            values.get("timezone"), values.get("browser_timezone")
        )
        # An explicit zone from an older tab is checked strictly (#1679).
        if fmt not in FORMATS or (zone != "UTC" and zone not in timezone_names()):
            raise ValueError("Unknown download choice.")
        if values.get("list", UNLISTED) != UNLISTED:
            raise ValueError("Unknown list.")
        extra = {
            "format": fmt,
            "zone": ZoneInfo(zone),
            "unlisted": "list" in values,
        }
        paging = {"sort": values["sort"]} if "sort" in values else {}
    else:
        values = filters(request.GET, allowed=FILTERS | table_parameters())
        extra = {}
        paging = {key: values[key] for key in table_parameters() if key in values}
    # Refuse a bad table choice now, as a 400, not while rendering.
    paginate([], paging, sorting=SORTING)
    return (
        RenewalQuery.parse({key: values[key] for key in FILTERS if key in values}),
        paging,
        extra,
    )


def _respond(request, campaign_id, *, export, render):
    """Shared admission, read guard, audit and failure handling.

    ``render(rows, counts, ministries, query, paging, extra)`` returns the
    bytes of the page or file: the filtered rows, each Status's count, the
    campaign's Ministries, the filters, the table choices and ``extra``: the
    answers read, the ParishSoft data's time, the rows before any filter
    (``total``), the memberships without a row (``others``) and, for a
    download, its format, zone and whether it is their file (``unlisted``:
    ``rows`` are then theirs). Both read on the
    web connection under the interactive campaign read guard; a download is
    rendered in memory, not through the download pool, whose login cannot
    read the response and source tables the report needs (as for
    Limitations, #557).
    """
    finish, handed_off = None, False
    action = (
        Action.MEMBERSHIPS_TO_RENEW_EXPORTED
        if export
        else Action.MEMBERSHIPS_TO_RENEW_VIEWED
    )
    try:
        service = runtime()
        principal = _principal(request, service.store, export=export)
        admit_report_read(campaign_id)
        try:
            query, paging, extra = _choices(request, export)
        except ValueError:
            return _error(400)
        finalized, count, context = False, 0, {}

        def finish(completed, unfinished=Outcome.FAILED):
            """Audit completion once, after releasing the read transaction."""
            nonlocal finalized
            if finalized:
                return
            finalized = True
            try:
                _audit(
                    action,
                    principal,
                    campaign_id,
                    Outcome.SUCCEEDED if completed else unfinished,
                    {"count": count} | context,
                )
            except (DatabaseError, StorageInvariantError) as error:
                emit_failure(error, event=Event.REPORT_AUDIT_FAILED)

        def authorize(guard):
            """A role change while the report is produced ends it."""
            nonlocal principal
            fresh = _principal(request, service.store, read_only=True, export=export)
            if fresh.identity != principal.identity:
                raise PermissionError("Memberships to renew access changed.")
            principal = fresh
            admit_report_read(campaign_id)

        def content():
            """Only detached, authorized rows reach the template or file."""
            nonlocal count
            # The answers that count now, chosen once inside the guard.
            scope = counted_now(campaign_id)
            drawn_answers.check(request, scope)
            extra["scope"] = scope
            before = current_snapshot()
            reading = Reading()
            rows, ministries, extra["as_of"] = read_rows(campaign_id, scope, reading)
            extra["others"] = others = unlisted.find(rows, reading)
            # Before any filter, so an empty table can say why (UI-R-031).
            extra["total"] = len(rows)
            # A Ministry the campaign does not ask about simply lists none.
            shown, counts = choose(rows, query)
            if extra.get("unlisted"):
                shown = unlisted.named_rows(campaign_id, others, reading)
            count = len(shown)
            # The names come from the current snapshot: the audit names it
            # only when a refresh did not replace it while the report ran.
            if before is not None and current_snapshot() == before:
                context["snapshot_id"] = before
            if query.ministry:
                context["ministry_duid"] = int(query.ministry)
            if automatic_read(request):
                # The page's own re-read, not a person's (#1620, #4463).
                context["automatic"] = True
            context.update(testing_files.audit_mode(scope))
            return iter((render(shown, counts, ministries, query, paging, extra),))

        response = campaign_response(
            request,
            [campaign_id],
            authorize=authorize,
            open_content=content,
            on_close=finish,
            # No filename: that would route the read through the download pool.
            **({"content_type": FORMATS[extra["format"]]} if export else {}),
        )
        if response.status_code == 503 and not response.streaming:
            return _error(503)
        handed_off = response.status_code == 200 and response.streaming
        if export and handed_off:
            name = testing_files.download_name(
                "stewardship-memberships-not-listed"
                if extra["unlisted"]
                else "stewardship-memberships-to-renew",
                datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ"),
                extra["format"],
                testing_files.is_testing(extra["scope"]),
            )
            for header, value in download_headers(
                name, content_type=FORMATS[extra["format"]]
            ).items():
                response[header] = value
        return response
    except drawn_answers.AnswersChanged:
        return drawn_answers.refusal(export=export)
    except pdf_deadline.PdfTooLong:
        finish(False, Outcome.DENIED)
        return pdf_deadline.refusal("memberships_to_renew")
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return _error(503)
    except ValueError as error:
        emit_failure(error, event=Event.REPORT_SHAPING_FAILED)
        return _error(503)
    finally:
        if finish is not None and not handed_off:
            finish(False)


@require_safe
def report(request, campaign_id):
    """The page: the filtered rows, sorted and paged, with their download."""

    def render(rows, counts, ministries, query, paging, extra):
        """The page, whose table region redraws in place."""
        table = paginate(
            rows, paging, carry=list(query.form_values().items()), sorting=SORTING
        )
        # Each shown Family name opens its Timeline (#1570): one read.
        link_families(campaign_id, table.rows)
        return render_to_string(
            TEMPLATE,
            page_context(query, counts, ministries, extra["total"])
            | {
                "table": table,
                "as_of": extra["as_of"],
                "others": extra["others"],
                "testing": testing_files.is_testing(extra["scope"]),
                # The answers the page is drawn with, which its in-place
                # reads send back (``drawn_answers``, #3151).
                "answers_scope": drawn_answers.token(extra["scope"]),
            }
            # That ParishSoft's new data is refused; the page re-reads itself
            # once when data is in (#4463).
            | refused_refresh_context(reread=True),
            request=request,
        ).encode()

    return _respond(request, campaign_id, export=False, render=render)


def export_body(
    campaign_id,
    rows,
    query,
    ministries,
    fmt,
    zone,
    *,
    data_as_of=None,
    testing=False,
    others=None,
):
    """The filtered rows as the chosen file's bytes, times in ``zone``.

    The CSV is the table alone; the XLSX's "Report information" sheet and
    the PDF's page frame also name the parish, the campaign, the download
    time, the ParishSoft data's (``data_as_of``) and the filters. The PDF
    dates itself in the parish's date format. With ``others`` the rows are the
    memberships that aren't on the list, and no filter applies to them.
    """
    table = KEPT if others is None else unlisted.TABLE
    # Marks each Family that left the campaign, as on the page: one read.
    link_families(campaign_id, rows)
    if fmt == "csv":
        return renewals_csv(rows, zone, table=table, testing=testing)
    parish = (
        SystemConfiguration.objects.select_related("active_configuration__parish")
        .get()
        .active_configuration.parish
    )
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    context = dict(
        parish=parish.name,
        campaign=campaign.active_configuration.name,
        # Truncated so Downloaded at keeps Created's second (#2453).
        as_of=dates.download_instant(database_now()),
        data_as_of=data_as_of,
        table=table,
        testing=testing,
    )
    with dates.using(parish.date_format):
        filters = (
            filter_words(query, dict(ministries).get(int(query.ministry or 0)))
            if others is None
            else unlisted.scope_words(others)
        )
        make = renewals_xlsx if fmt == "xlsx" else renewals_pdf
        return make(rows, zone, filters=filters, **context)


@page_download("memberships_to_renew")
@require_POST
def export(request, campaign_id):
    """Download the filtered rows as CSV, XLSX or PDF, in the table's sort."""

    def render(rows, counts, ministries, query, paging, extra):
        """Every filtered row, sorted as the table is."""
        ordered = (
            rows
            if extra["unlisted"]
            else SORTING.sort_rows(rows, SORTING.parse(paging))
        )
        return export_body(
            campaign_id,
            ordered,
            query,
            ministries,
            extra["format"],
            extra["zone"],
            data_as_of=extra["as_of"],
            testing=testing_files.is_testing(extra["scope"]),
            others=extra["others"] if extra["unlisted"] else None,
        )

    return _respond(request, campaign_id, export=True, render=render)
