"""Admin/Staff Census changes worklist, with CSV, XLSX and PDF downloads (#528).

The page and its downloads follow the Limitations report
(``limitation_views``): filters, sorting and paging travel in CSRF-protected
POST bodies, so search text never reaches an address; the table pages and
sorts in place; a download is the filtered list rendered in memory, in the
timezone the page chose (this browser's); and every view and download is
audited as a count only.

The page is the census stream's review worklist (#1683; the shared
``components/review-worklist.html``): a row's Accept, Edit, Ignore, Back to
review or Entered by hand, and the bulk bar's, post to the page itself with
the page's filters and table choices (``review_worklist.read_decision``), so
the answer is the same page, refreshed in place, with a notice naming the
row. ``census_worklist`` builds the rows and records the decisions.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_http_methods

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
from parishkit.stewardship.responses.census_additions import AddRefusal
from parishkit.stewardship.responses.census_resolution import InvalidMemberId
from parishkit.stewardship.responses.census_review import (
    InvalidEdit,
    KeyRebound,
    campaign_today,
)
from parishkit.stewardship.schema_primitives import timezone_names
from parishkit.stewardship.source.snapshot_names import current_data_time
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import dates, drawn_answers, pdf_deadline, review_live
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.exports import (
    DEFAULT_EXPORT_FORMAT,
    download_headers,
    page_download,
)
from parishkit.stewardship.web.refusals import (
    Refusal,
    only_reads,
    with_codes,
    with_status_code,
)
from parishkit.stewardship.web.responses import campaign_response
from parishkit.stewardship.web.review_worklist import (
    DECISION_FIELDS,
    RETIRED_DATES,
    drop_retired_dates,
    page_fields,
    read_decision,
    record,
)
from parishkit.stewardship.web.tables import (
    Sorting,
    fold,
    name_order,
    paginate,
    table_parameters,
)

from . import census_publication, testing_files
from .census_changes import (
    KINDS,
    OPEN_CHOICE,
    ROUTES,
    STATUSES,
    CensusQuery,
    census_changes,
    census_csv,
    census_pdf,
    census_xlsx,
    filter_words,
)
from .census_worklist import LINK_DEFAULTS, CensusDecisions, add_fields, worklist_page
from .export_services import admit_campaign
from .export_views import SAFE_FAILURES
from .family_links import link_families
from .late_answers import mark_late
from .ministry_followup import EXPORT_PDF_LIMIT
from .read_admission import admit_report_read
from .refused_refresh import refused_refresh_context
from .response_dashboard import counted_now

# The most rows one page may list. Each row draws its own forms and dialogs, and
# with 2,600 rows the browser only laying them out takes seconds, again at
# each decision (#4464).
ALL_LIMIT = 1_000
FORMATS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
ROUTE_LABELS = dict(
    zip(
        ROUTES,
        ("Automatic and by hand", "Automatic only", "By hand only"),
        strict=True,
    )
)
KIND_LABELS = dict(
    zip(
        KINDS,
        ("Every kind", "Contact details", "Moved", "Deceased", "New Member"),
        strict=True,
    )
)


# What a GET of the page may carry: the filters a link may (the view's own
# address, census_worklist.link_pairs) and the table's choices.
LINK_PARAMETERS = frozenset(LINK_DEFAULTS) | table_parameters()


def _text(value):
    """Case-insensitive text sort key; a missing value sorts as empty."""
    return (value or "").casefold()


# The list is complete in memory, so every column sorts here. Rows equal in
# the chosen column keep the default order (UX conventions, "Default row
# order", #2124): the Family's name, its DUID (so a Family's rows stay together), then
# the Family's own changes and each Member's in household order (#3259),
# What changed and the change's own id.
SORTING = Sorting.by_column(
    {
        "family": lambda row: fold(row["family_name"]) or None,
        "duid": lambda row: row["family_duid"],
        "who": lambda row: _text(row["who"]),
        # Members by DUID; New Members and household (Family) rows, which
        # have none, follow them.
        "member_duid": lambda row: (
            row["member_duid"] is None,
            row["member_duid"] or 0,
        ),
        "what": lambda row: _text(row["label"]),
        "status": lambda row: list(STATUSES).index(row["status"]),
        "submitted": lambda row: row["submitted_at"],
    },
    default="family",
    descending_first={"submitted"},
    then=lambda row: name_order(
        row["family_name"],
        row["family_duid"],
        row["place"],
        _text(row["label"]),
        str(row["id"]),
    ),
)


def paging_values(parameters):
    """Remove and return the table's page/size/sort values from the form.

    ``parameters`` is a mutable QueryDict. The values only choose what the
    screen shows, so they never reach the filters; a download takes the sort
    alone (``Sorting.take``).
    """
    values = {}
    for name in table_parameters():
        found = parameters.pop(name, None)
        if found is None:
            continue
        if len(found) != 1:
            raise ValueError("Table choices must be single values.")
        values[name] = found[0]
    # Refuse a bad choice now, as a 400, not later while rendering the page.
    paginate([], values, sorting=SORTING)
    return values


def _principal(request, store, *, read_only=False, export=False):
    """Every request reloads current policy; Ministry leaders never qualify."""
    # A review region's check (#2174) never extends the sign-in.
    principal = authenticated_admin(
        request,
        store=store,
        activity=not read_only
        and not automatic_read(request)
        and not review_live.checking(request),
        read_only=read_only,
    )
    require(principal, Capability.VIEW_CENSUS)
    if export and not allows(principal, Capability.REPORT_EXPORT):
        raise PermissionError("Census changes are unavailable.")
    return principal


def _error(campaign_id, *, status):
    """No private filter or exception values, and a way back to the page."""
    debug_swallowed("report request refused")
    response = HttpResponse(
        render_to_string(
            "stewardship/census-changes-error.html",
            {"campaign_id": campaign_id, "status": status},
        ),
        status=status,
        headers={"Cache-Control": "no-store"},
    )
    response.stewardship_safe_error = True
    if status == 503:
        response["Retry-After"] = "5"
    # The refusal log's codes for this page of its own (#1403).
    return with_status_code(response)


def _audit(
    action, principal, campaign_id, outcome, count=0, *, automatic=False, **extra
):
    """Retain access evidence as a count only, never a name or filter.

    ``automatic`` marks a review region's check that brought changed rows in
    (#2174), as a report's automatic view is marked (#1620). ``extra`` is a
    Testing file's ``report_mode`` (``testing_files.audit_mode``).
    """
    context = {"outcome": outcome, "count": count} | extra
    if automatic:
        context["automatic"] = True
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
            context=context,
        )


def _choices(parameters, *, export):
    """Parse the posted form: paging (page) or format, zone and sort (download).

    The download's zone is the browser's, posted unasked, or an explicit
    ``timezone`` from an older tab (``dates.download_zone``, #1679).
    """
    extra = {}
    if export:
        fmt = parameters.pop("format", [DEFAULT_EXPORT_FORMAT])
        chosen = parameters.pop("timezone", [None])
        browser = parameters.pop("browser_timezone", [None])
        if len(fmt) != 1 or len(chosen) != 1 or len(browser) != 1:
            raise ValueError("Invalid census change export choice.")
        zone = dates.download_zone(chosen[0], browser[0])
        if fmt[0] not in FORMATS or (zone != "UTC" and zone not in timezone_names()):
            raise ValueError("Invalid census change export choice.")
        extra = {
            "format": fmt[0],
            "zone": ZoneInfo(zone),
            "sort": SORTING.take(parameters),
        }
    else:
        extra["paging"] = paging_values(parameters)
    return extra


# A refused edit value's static reason, shown at its field in the dialog.
EDIT_REFUSED = "Correct the value, then save it again."
REBOUND = Refusal(
    "This page was already used to record different choices, so nothing was recorded.",
    "Reload the page, then try again.",
)


def _edit_refusal(error):
    """The page's answer to an edited value the change cannot take.

    Its static reason, shown in place at the editor's field (an address: at
    each part with a reason of its own) and logged by the shared refusal
    hook with the field's name only.
    """
    fields = [
        FieldError(ErrorCode.INVALID, f"value_{part}") for part in error.fields
    ] or [FieldError(ErrorCode.INVALID, "value")]
    return validation_response(fields, refusal=Refusal(str(error), EDIT_REFUSED))


# A refused ParishSoft Member DUID's fix (#1749), beside its static reason; a
# correction's (#1773) cannot be left blank.
MEMBER_DUID_REFUSED = (
    "Correct the Member DUID, or leave it blank, then record it again."
)
MEMBER_DUID_CORRECTION_REFUSED = "Correct the Member DUID, then record it again."


def _add_refusal(error):
    """The page's answer to an Add, or a reopen, the reader can correct (#1710).

    Its static reason and next step, shown in the dialog at the fields it
    names (``AddRefusal.field_ids``), with its closed code for the refusal
    log.
    """
    fields = [FieldError(ErrorCode.INVALID, name) for name in error.field_ids]
    return with_codes(
        validation_response(fields, refusal=Refusal(str(error), error.fix)),
        error.code,
    )


def _respond(request, campaign_id, *, export, render):
    """Shared admission, purge protection, audit and failure handling.

    ``render(result, query, extra)`` returns the bytes. Both the page and a
    download read on the web connection under the interactive campaign read
    guard; a download is rendered in memory, not a stored export file, as
    the Limitations report's is (see ``limitation_views._respond``).
    """
    finish, handed_off = None, False
    action = Action.CENSUS_CHANGES_EXPORTED if export else Action.CENSUS_CHANGES_VIEWED
    try:
        service = runtime()
        principal = _principal(request, service.store, export=export)
        admit_report_read(campaign_id)
        # An in-place read of a page drawn with answers that no longer count
        # (#3151) is refused before a decision is recorded or anything is
        # read or audited; ``content`` checks again inside the guard.
        drawn_answers.check(request, counted_now(campaign_id))
        try:
            if request.GET and (export or request.method != "GET"):
                raise ValueError("Census change filters require private POST state.")
            # A GET carries only the choices a link may (R38 finding 6): the
            # view's own address, which the page puts in the address bar, so
            # a reload draws the same view; the name search never does.
            # The retired Submitted from and Through (#1888) are dropped
            # unread, from a link and a form alike, never refused.
            # A review region's check (#2174) carries its drawn items alone.
            live = None if export else review_live.drawn(request)
            if live is not None and not review_live.alone(request):
                raise ValueError("A live read carries nothing else.")
            if (
                set(request.GET)
                - LINK_PARAMETERS
                - RETIRED_DATES
                - {
                    review_live.LIVE,
                    review_live.COLUMNS,
                }
            ):
                raise ValueError("Census change links carry no private filter.")
            parameters = drop_retired_dates(
                (request.GET if request.method == "GET" else request.POST).copy()
            )
            parameters.pop("csrfmiddlewaretoken", None)
            parameters.pop(review_live.LIVE, None)
            parameters.pop(review_live.COLUMNS, None)
            decision = None if export else read_decision(parameters)
            extra = _choices(parameters, export=export)
            if not export and "stage" not in parameters:
                # The worklist opens on To review and Conflict together, the
                # count the menu's badge and Home show (#2331; review
                # pipeline spec, "Review worklist").
                parameters["stage"] = OPEN_CHOICE
            query = CensusQuery.parse(parameters)
            extra["live"] = live
            if live is not None:
                # Every change, History included, whatever the filters, so
                # a drawn change that moved stage is still found; unpaged.
                query = CensusQuery(status="all", history="yes")
                extra["paging"] = review_live.EVERY_ROW
            # Recorded in its own work transaction, before the page's read,
            # so the page that answers shows the result.
            if decision is not None:
                extra["notice"] = record(
                    CensusDecisions(service.store, campaign_id), principal, decision
                )
        except KeyRebound:
            # The same drawn form was sent again with other choices (its
            # first answer was lost): nothing was saved, and a reload draws
            # fresh forms with fresh keys.
            return validation_response(
                [FieldError(ErrorCode.STALE)], status=409, refusal=REBOUND
            )
        except AddRefusal as error:
            return _add_refusal(error)
        except InvalidEdit as error:
            return _edit_refusal(error)
        except InvalidMemberId as error:
            # A New Member's Member DUID the mark cannot take, shown in place
            # at the dialog's field (#1749).
            return validation_response(
                [FieldError(ErrorCode.INVALID, "value_member")],
                refusal=Refusal(
                    str(error),
                    MEMBER_DUID_CORRECTION_REFUSED
                    if error.correcting
                    else MEMBER_DUID_REFUSED,
                ),
            )
        except ValueError:
            # A malformed form, or a decision the change's stage does not
            # offer: a 400, as a bad filter is.
            return _error(campaign_id, status=400)
        finalized, count = False, 0

        def finish(completed, unfinished=Outcome.FAILED):
            """Audit completion once, after releasing the read transaction."""
            nonlocal finalized
            if finalized:
                return
            finalized = True
            live = extra.get("live") if not export else None
            # A check that found nothing changed showed nothing (#2174).
            if live is not None and completed and not count:
                return
            try:
                _audit(
                    action,
                    principal,
                    campaign_id,
                    Outcome.SUCCEEDED if completed else unfinished,
                    count,
                    automatic=live is not None,
                    **testing_files.audit_mode(extra.get("scope") if export else None),
                )
            except (DatabaseError, StorageInvariantError) as error:
                emit_failure(error, event=Event.REPORT_AUDIT_FAILED)

        def authorize(guard):
            """A role change while the list is produced ends it."""
            nonlocal principal
            fresh = _principal(request, service.store, read_only=True, export=export)
            if fresh.identity != principal.identity:
                raise PermissionError("Census change access changed.")
            principal = fresh
            admit_report_read(campaign_id)

        def content():
            """Only detached authorized data reaches the template or file writer.

            The answers that count now (#3151) are chosen here, inside the
            read guard (which waits for go-live), once for the whole page:
            a Testing rehearsal's changes while the site is in Testing mode,
            the live ones otherwise. An in-place read of a page drawn with
            other answers is refused before anything is read
            (``drawn_answers``), and so is a download from one; a Testing
            rehearsal's file says it is one (``testing_files``).
            """
            nonlocal count
            scope = counted_now(campaign_id)
            drawn_answers.check(request, scope)
            extra["scope"] = scope
            if export:
                extra["data_as_of"] = current_data_time()
            result = census_changes(campaign_id, query, principal, scope=scope)
            count = len(result["rows"])
            page = render(result, query, extra)
            # A check counts only the changed rows it brought in.
            count = extra.get("live_count", count)
            return iter((page,))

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
            return _error(campaign_id, status=503)
        handed_off = response.status_code == 200 and response.streaming
        if export and handed_off:
            for name, value in download_headers(
                export_file_name(
                    extra["format"],
                    datetime.now(UTC),
                    testing=testing_files.is_testing(extra["scope"]),
                ),
                content_type=FORMATS[extra["format"]],
            ).items():
                response[name] = value
        return response
    except drawn_answers.AnswersChanged:
        return drawn_answers.refusal(export=export)
    except pdf_deadline.PdfTooLong:
        finish(False, Outcome.DENIED)
        return pdf_deadline.refusal("census_changes")
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return _error(campaign_id, status=503)
    except ValueError as error:
        emit_failure(error, event=Event.REPORT_SHAPING_FAILED)
        return _error(campaign_id, status=503)
    finally:
        if finish is not None and not handed_off:
            finish(False)


@only_reads(*DECISION_FIELDS)
@require_http_methods(["GET", "POST"])
def report(request, campaign_id):
    """The default GET shows the changes To review and Conflict together
    (#2331); filters use POST, and a GET may carry the view's own address
    (its link-safe choices, R38)."""

    def render(result, query, extra):
        """The census stream's review worklist: one table, redrawn in place."""
        action = reverse("admin:census_changes")
        live = extra["live"]
        table = paginate(
            review_live.pick(result["rows"], live),
            extra["paging"],
            carry=list(page_fields(query.form_values()).items()),
            sorting=SORTING,
            all_limit=ALL_LIMIT,
        )
        # Each shown Family name opens its Timeline (#1570): one read of
        # the page's Family record ids.
        link_families(campaign_id, table.rows)
        # Other campaign work (a restore review, cleanup, purge or go-live
        # step) holds the campaign: the page offers no actions, as the
        # services would refuse them, and says why.
        mutable = True
        try:
            admit_campaign(campaign_id, mutating=True)
        except PermissionError:
            mutable = False
        # The current Testing rehearsal's changes (#3151) are reviewed as
        # live ones are, under the shared notice.
        testing = extra["scope"].mode == "testing"
        worklist, table = worklist_page(
            result,
            query,
            table,
            action,
            mutable=mutable,
            paging=extra["paging"],
            testing=testing,
        )
        if live is not None:
            # A review region's check: only the rows that changed, or
            # nothing (#2174).
            worklist, table, extra["live_count"] = review_live.narrow(
                worklist, table, live
            )
            if not table.rows:
                return b""
        return render_to_string(
            "stewardship/census-changes.html",
            {
                "worklist": worklist,
                "table": table,
                "campaign_id": campaign_id,
                "query": query,
                "query_fields": page_fields(query.form_values()),
                "export_pdf_limit": EXPORT_PDF_LIMIT,
                "route_choices": ROUTE_LABELS.items(),
                "kind_choices": KIND_LABELS.items(),
                "notice": extra.get("notice"),
                # The latest date an edited birth or death date may hold:
                # the campaign's today, as the server checks it.
                "edit_today": campaign_today(
                    Campaign.objects.select_related("active_configuration").get(
                        pk=campaign_id
                    )
                ).isoformat(),
                "mutable": mutable,
                # The Add dialog's choices (#1710): what may change, and the
                # ignored changes an addition may be added in place of.
                "add_fields": add_fields(),
                "add_replaceable": result["replaceable"],
                "administrator": result["administrator"],
                # Update ParishSoft's link (#528, ADM-09; #1688), the
                # Administrator's: unavailable, with its reason, while the
                # deployment's parishsoft_publication setting is off.
                "publication_on": census_publication.enabled(),
                # The answers the page is drawn with, which its in-place
                # reads send back (``drawn_answers``, #3151).
                "answers_scope": drawn_answers.token(extra["scope"]),
                # That ParishSoft's new data is refused (#4463); a review
                # region's check reads only rows.
                **({} if live is not None else refused_refresh_context()),
            },
            request=request,
        ).encode()

    return _respond(request, campaign_id, export=False, render=render)


def export_file_name(fmt, now, *, testing=False):
    """The download's file name, stamped with the UTC instant ``now``."""
    return testing_files.download_name(
        "stewardship-census-changes", now.strftime("%Y%m%d-%H%M%SZ"), fmt, testing
    )


def export_body(
    campaign_id, result, fmt, zone, *, data_as_of=None, filters="", testing=False
):
    """The filtered list as the chosen file's bytes, times in ``zone``.

    The page's download renders its CSV, XLSX and PDF here alone, so the
    three cannot drift. The PDF's page
    frame and the XLSX's "Report information" sheet (#926) also name the
    parish, campaign, download time and the time of the ParishSoft data,
    ``data_as_of``, and the ``filters`` in words; the PDF dates itself in the
    parish's date format, lent explicitly so the file never depends on the
    request's date middleware (as the response lists' downloads do). The
    CSV is only the table, so it reads none of them. Every format marks
    the Families no longer in this campaign, as the page does (#2331), and the
    Late changes (#4329): one read each for all the rows. ``testing`` says the
    changes are a Testing rehearsal's, which the file then says
    (``testing_files``, #3151).
    """
    link_families(campaign_id, result["rows"])
    mark_late(campaign_id, result["rows"])
    if fmt == "csv":
        return census_csv(result, zone, testing=testing)
    parish = (
        SystemConfiguration.objects.select_related("active_configuration__parish")
        .get()
        .active_configuration.parish
    )
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    context = {
        "parish": parish.name,
        "campaign": campaign.active_configuration.name,
        # Truncated so Downloaded at keeps Created's second (#2453).
        "as_of": dates.download_instant(database_now()),
        "data_as_of": data_as_of,
        "filters": filters,
        "testing": testing,
    }
    if fmt == "xlsx":
        return census_xlsx(result, zone, **context)
    with dates.using(parish.date_format):
        return census_pdf(result, zone, **context)


@page_download("census_changes")
@require_http_methods(["POST"])
def export(request, campaign_id):
    """Download the filtered list as CSV, XLSX or PDF, in the table's sort."""

    def render(result, query, extra):
        """The chosen file format, with times in the chosen timezone."""
        # The page offers no such PDF; this answers a stale one before any page
        # is drawn (#4464).
        if extra["format"] == "pdf" and len(result["rows"]) > EXPORT_PDF_LIMIT:
            raise pdf_deadline.PdfTooLong
        rows = SORTING.sort_rows(result["rows"], extra["sort"])
        return export_body(
            campaign_id,
            result | {"rows": rows},
            extra["format"],
            extra["zone"],
            data_as_of=extra["data_as_of"],
            filters=filter_words(query),
            testing=testing_files.is_testing(extra["scope"]),
        )

    return _respond(request, campaign_id, export=True, render=render)
