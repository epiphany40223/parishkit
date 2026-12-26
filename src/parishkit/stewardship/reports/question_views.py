"""Answers to your questions: the page and its download (#1063).

``questions`` reads and shapes the rows; this module admits the reader, reads under
the interactive campaign read guard, audits and renders, as ``renewal_views`` does.
Administrators and Staff may open it (``CAMPAIGN_REPORT``, as Limitations); a Ministry
leader never may.

The filters name a question and a choice by ID, never in words, so the page is an
ordinary GET table. An audit entry holds the count, the answers' mode and the
ParishSoft data read. It doesn't say which question was chosen, and nothing here logs
a question or an answer.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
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
from parishkit.stewardship.web import dates, drawn_answers
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.exports import (
    DEFAULT_EXPORT_FORMAT,
    download_headers,
    page_download,
)
from parishkit.stewardship.web.refusals import Refusal, with_status_code
from parishkit.stewardship.web.responses import campaign_response
from parishkit.stewardship.web.security import private_response
from parishkit.stewardship.web.tables import paginate, table_parameters

from . import testing_files
from .export_views import SAFE_FAILURES
from .family_links import link_families
from .questions import (
    PDF_ROW_LIMIT,
    SORTING,
    AnswersQuery,
    PdfTooLong,
    QuestionsChanged,
    answers_csv,
    answers_pdf,
    answers_xlsx,
    filter_words,
    page_context,
    read_answers,
    refuse_long_pdf,
    shown_by,
)
from .read_admission import admit_report_read
from .response_dashboard import counted_now

TEMPLATE = "stewardship/question-answers.html"
ERROR_TEMPLATE = "stewardship/question-answers-error.html"
FILTERS = frozenset({"question", "answer"})
FORMATS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
# What the download's form posts: the page's filters and sort, the format, and the
# browser's zone.
EXPORT_FIELDS = FILTERS | {"csrfmiddlewaretoken", "sort", "format", "browser_timezone"}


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
        raise PermissionError("Downloads of the answers are unavailable.")
    return principal


def _error(status):
    """No filter or exception values, and a way back to the report."""
    debug_swallowed("answers to your questions refused")
    response = HttpResponse(
        render_to_string(ERROR_TEMPLATE, {"status": status}),
        status=status,
        headers={"Cache-Control": "no-store"},
    )
    response.stewardship_safe_error = True
    if status == 503:
        response["Retry-After"] = "5"
    return with_status_code(response)


def _too_long(query):
    """The answer to a PDF above the limit: what to do instead, and a way back.

    With a question already chosen in ``query``, choosing one is no way out.
    The page offers no PDF for such a list, so this answers a page drawn before the
    list grew, or a hand-made form.
    """
    return validation_response(
        [FieldError(ErrorCode.INVALID, "format")],
        refusal=Refusal(
            format_lazy(
                _("The PDF is limited to {limit} rows."), limit=f"{PDF_ROW_LIMIT:,}"
            ),
            fix=_("Choose XLSX or CSV.")
            if query.question
            else _("Choose one question, or XLSX or CSV."),
            link=reverse("admin:question_answers"),
            link_label=_("Return to Answers to your questions"),
        ),
    )


def _audit(action, principal, campaign_id, outcome, context):
    """Record the read with its count; never a name, a question or an answer."""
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
    """``(query, paging, extra)``: the filters, the table's choices and the file's.

    Anything the page doesn't offer is a ValueError, the page's 400.
    """
    if export:
        if request.GET:
            raise ValueError("The download takes its form only.")
        values = filters(request.POST, allowed=EXPORT_FIELDS)
        fmt = values.get("format", DEFAULT_EXPORT_FORMAT)
        zone = dates.download_zone(None, values.get("browser_timezone"))
        if fmt not in FORMATS or (zone != "UTC" and zone not in timezone_names()):
            raise ValueError("Unknown download choice.")
        extra = {"format": fmt, "zone": ZoneInfo(zone)}
        paging = {"sort": values["sort"]} if "sort" in values else {}
    else:
        values = filters(request.GET, allowed=FILTERS | table_parameters())
        extra = {}
        paging = {key: values[key] for key in table_parameters() if key in values}
    # Refuse a bad table choice now, as a 400, not while rendering.
    paginate([], paging, sorting=SORTING)
    return AnswersQuery.parse(values), paging, extra


def _respond(request, campaign_id, *, export, render):
    """Shared admission, read guard, audit and failure handling.

    ``render(questions, rows, query, paging, extra)`` returns the bytes of the page or
    the file: the campaign's questions, every row, the filters that fit them, the
    table's choices and ``extra``, the answers' scope and, for a download, its format
    and zone. Both read on the web connection; a download is rendered in memory, since
    the download pool's login can't read responses (as for Limitations, #557).
    """
    finish, handed_off = None, False
    action = (
        Action.QUESTION_ANSWERS_EXPORTED if export else Action.QUESTION_ANSWERS_VIEWED
    )
    try:
        service = runtime()
        principal = _principal(request, service.store, export=export)
        admit_report_read(campaign_id)
        try:
            asked_for, paging, extra = _choices(request, export)
        except ValueError:
            return _error(400)
        finalized, count, context = False, 0, {}

        def finish(completed):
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
                    Outcome.SUCCEEDED if completed else Outcome.FAILED,
                    {"count": count} | context,
                )
            except (DatabaseError, StorageInvariantError) as error:
                emit_failure(error, event=Event.REPORT_AUDIT_FAILED)

        def authorize(guard):
            """A role change while the report is produced ends it."""
            nonlocal principal
            fresh = _principal(request, service.store, read_only=True, export=export)
            if fresh.identity != principal.identity:
                raise PermissionError("Access to the answers changed.")
            principal = fresh
            admit_report_read(campaign_id)

        def content():
            """Only detached, authorized rows reach the template or the file."""
            nonlocal count
            # The answers that count now, chosen once inside the guard.
            scope = counted_now(campaign_id)
            drawn_answers.check(request, scope)
            extra["scope"] = scope
            before = current_snapshot()
            questions, rows = read_answers(campaign_id, scope, before)
            query = asked_for.fitted(questions)
            if export and (not questions or query != asked_for):
                # A file of other rows than the page lists would mislead.
                raise QuestionsChanged
            count = sum(shown_by(row, query) for row in rows)
            if export:
                refuse_long_pdf(extra["format"], count)
            # The names come from the current ParishSoft data: the entry names it only
            # when a refresh didn't replace it while the report ran.
            if before is not None and current_snapshot() == before:
                context["snapshot_id"] = before
            context.update(testing_files.audit_mode(scope))
            return iter((render(questions, rows, query, paging, extra),))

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
                "stewardship-answers-to-your-questions",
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
    except QuestionsChanged:
        return private_response(
            "A question or choice changed, so nothing was exported. Reload the page.\n",
            status=409,
        )
    except PdfTooLong:
        return _too_long(asked_for)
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

    def render(questions, rows, query, paging, extra):
        """The page, whose table region redraws in place."""
        table = paginate(
            [row for row in rows if shown_by(row, query)],
            paging,
            carry=list(query.form_values().items()),
            sorting=SORTING,
        )
        # Each shown Family name opens its Timeline (#1570): one read for the page.
        link_families(campaign_id, table.rows)
        return render_to_string(
            TEMPLATE,
            page_context(questions, rows, query)
            | {
                "table": table,
                "testing": testing_files.is_testing(extra["scope"]),
                # The answers the page is drawn with, which its in-place reads send
                # back (``drawn_answers``, #3151).
                "answers_scope": drawn_answers.token(extra["scope"]),
            },
            request=request,
        ).encode()

    return _respond(request, campaign_id, export=False, render=render)


def export_body(campaign_id, rows, filtered, fmt, zone, *, testing=False):
    """``rows`` as the chosen file's bytes, times in ``zone``.

    The CSV is the table alone; the XLSX's "Report information" sheet and the PDF's
    page frame also name the parish, the campaign, the download time and the filters
    (``filtered``, in words).
    """
    if fmt == "csv":
        return answers_csv(rows, zone, testing=testing)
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
        filters=filtered,
        testing=testing,
    )
    if fmt == "xlsx":
        return answers_xlsx(rows, zone, **context)
    with dates.using(parish.date_format):
        return answers_pdf(rows, zone, **context)


@page_download("question_answers")
@require_POST
def export(request, campaign_id):
    """Download the filtered rows as CSV, XLSX or PDF, in the table's sort."""

    def render(questions, rows, query, paging, extra):
        """Every filtered row, sorted as the table is."""
        ordered = SORTING.sort_rows(
            [row for row in rows if shown_by(row, query)], SORTING.parse(paging)
        )
        return export_body(
            campaign_id,
            ordered,
            filter_words(questions, query),
            extra["format"],
            extra["zone"],
            testing=testing_files.is_testing(extra["scope"]),
        )

    return _respond(request, campaign_id, export=True, render=render)
