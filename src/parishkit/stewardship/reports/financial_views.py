"""Private native Admin/Staff financial stewardship detail report.

Every Staff member opens the page for its campaign-wide totals and charts;
the Family table, its filters and its export are for those holding the
Family pledges designation (``FINANCIAL_DETAIL``, #3018). Anyone else sees
the summary of the whole chosen population and one notice in place of the
rest, and a request that carries a filter is refused with the
designation's role refusal: a narrowed summary (one Family's name, say)
would be that Family's pledge.

While the site is in Testing mode, every figure is of the current
rehearsal's answers (the answers that count now, #3151), under the shared
Testing answers notice, and an export holds them, marked Testing.
"""

from urllib.parse import urlencode
from uuid import uuid4

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods

from parishkit.stewardship.accounts.authentication import denial, runtime
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.accounts.role_refusal import require, role_denied
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import authenticated_admin
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.domain import Money
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.observability import Event, debug_swallowed, emit_failure
from parishkit.stewardship.source.snapshot_names import with_data_time
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import drawn_answers
from parishkit.stewardship.web.dates import UnknownZone
from parishkit.stewardship.web.filter_errors import (
    FilterError,
    error_context,
    line_sizes,
    refused,
)
from parishkit.stewardship.web.refusals import only_reads, with_status_code
from parishkit.stewardship.web.responses import campaign_response
from parishkit.stewardship.web.stat_tiles import tile
from parishkit.stewardship.web.tables import report_table

from .chart_specs import financial_charts
from .export_services import admit_campaign
from .export_views import SAFE_FAILURES
from .family_links import link_families
from .financial import (
    FIELD_MESSAGES,
    FINANCIAL_SORTING,
    FREQUENCY_LABELS,
    PAGE_SIZE,
    PAGE_SIZES,
    FinancialQuery,
    financial_page,
    giving_proof,
)
from .participation import SCOPE_CHOICE_LABEL, SCOPE_LABELS
from .read_admission import admit_report_read
from .report_paging import carried_filters, clamp_query, pop_page_size
from .response_dashboard import counted_now


def summary_tiles(summary, narrowed=False):
    """The summary of matching pledges as stat tiles (#720, #1540).

    The matching Families, their total annual pledges and how many said they
    cannot contribute financially. A total that cannot be added up reads "—"
    with its reason, never zero (ui-conventions "Stat tiles"). ``narrowed``
    says a filter leaves only some of the population's responders
    (``FinancialQuery.narrowed``).
    """
    total = summary["annual_total"]
    # Money refuses totals above $999,999,999.99, which MoneyAmount does
    # not; one parish's annual pledges never come near that, so the bound
    # is left to raise rather than handled.
    total = Money(total.cents) if total.available else None
    return [
        # The responders matching the filters. Unfiltered they are the
        # population's responders, in Campaign comparison's words; a filter
        # names them Matching Families (the table line's words, short enough
        # for one line at 320 px, so the tile row never grows and nothing
        # below moves), so a label never shows another page's figure
        # with a smaller value (ui-conventions "Population of report
        # figures": same label, same value, #2324).
        tile(
            "families",
            _("Matching Families") if narrowed else _("Families responded"),
            summary["families"],
        ),
        tile(
            "annual-total",
            _("Total annual pledges"),
            total,
            unknown_reason=_(
                "The total is added up only when every matching Family's "
                "pledge amount is known."
            )
            if total is None
            else "",
        ),
        tile("cannot-give", _("Cannot contribute financially"), summary["cannot_give"]),
    ]


# The element id of each filter field a refusal can be shown at (#1332).
FIELD_IDS = {
    "first_start": "first-start",
    "first_end": "first-end",
    "latest_start": "latest-start",
    "latest_end": "latest-end",
    "pledge_min": "pledge-min",
    "pledge_max": "pledge-max",
}
# The reserved message line each of them is described by: one per range,
# shown once after both its ends (UX conventions, Field errors).
FIELD_LINES = {
    "first_start": "first-response-dates",
    "first_end": "first-response-dates",
    "latest_start": "latest-response-dates",
    "latest_end": "latest-response-dates",
    "pledge_min": "pledge-range",
    "pledge_max": "pledge-range",
}


# The closed, non-identifying values the page's own address may carry
# (UX conventions, "Reload on a POST report", #1586): each is a closed
# vocabulary FinancialQuery.parse checks (a share method is an option's
# identity, never a Family's). The Families counted ``scope`` is the same
# parameter as the Response dashboard's (#2324). The search, the response
# dates and the pledge range stay in the POST body; the page number is
# never kept, since the list it numbered may have had a private filter.
LINK_FIELDS = ("scope", "active", "amount", "frequency", "share", "sort")


def scope_fields(query, table):
    """The fields each Families counted segment posts, by name (#2324).

    Each segment of the shared binary choice is a small POST form, as on
    Sent mail (#1575): it keeps the applied filters (the search and dates
    too, private state that never reaches a URL), the sort and the rows per
    page, and starts again at page 1, as a new filter does. The component
    leaves out ``scope``, which each segment's button sends. The Family
    status refinement is left at its default: it refines only the
    historical population, so a switch either way starts without it.
    """
    return {
        key: value
        for key, value in carried_filters(query) + table.view_fields
        if key != "active"
    }


def page_address(report_url, query, size):
    """The address bar after an in-place answer (``data-page-address``).

    ui-v1.js puts it in the address bar after each in-place answer, so a
    reload draws the same view from the page's GET: the ``LINK_FIELDS``
    values and the rows per page that differ from the defaults, in a fixed
    order, or the bare page when every one is the default.
    """
    defaults = FinancialQuery()
    values = [
        (key, getattr(query, key))
        for key in LINK_FIELDS
        if getattr(query, key) != getattr(defaults, key)
    ]
    if size != PAGE_SIZE:
        values.append(("size", str(size)))
    return report_url + ("?" + urlencode(values) if values else "")


def _parameters(request):
    """The submitted filters as a mutable QueryDict, without the CSRF token.

    A POST carries every filter privately. A GET may carry only the page's
    own address (``page_address``): the closed ``LINK_FIELDS`` and the rows
    per page, so a reload keeps the view; any other GET parameter is a
    ``ValueError`` (400), and a repeated or unknown value is refused by
    ``pop_page_size`` and ``FinancialQuery.parse`` as a POST's would be.
    A POST with a query string is refused too, so its filters never mix
    with an address's.
    """
    if request.method != "GET" and request.GET:
        raise ValueError("Financial filters require private POST state.")
    if request.method == "GET":
        if not set(request.GET) <= {*LINK_FIELDS, "size"}:
            raise ValueError("Financial filters require private POST state.")
        return request.GET.copy()
    parameters = request.POST.copy()
    parameters.pop("csrfmiddlewaretoken", None)
    return parameters


def _principal(request, store, *, read_only=False):
    """Every page reloads current policy; a Ministry leader never qualifies.

    The page needs campaign reporting; its Family rows need the Family
    pledges designation too (``detail``, #3018).
    """
    principal = authenticated_admin(
        request, store=store, activity=not read_only, read_only=read_only
    )
    return require(principal, Capability.CAMPAIGN_REPORT)


def detail(principal):
    """Whether ``principal`` sees each Family's pledge: the designation (#3018)."""
    return allows(principal, Capability.FINANCIAL_DETAIL)


def admit_filters(principal, query, refusal):
    """Refuse a filtered request from a reader without the designation (#3018).

    Without it the page shows only the whole chosen population, with no
    Filters panel, so a request carrying a filter (or one refused at a
    filter's field) was not made from the page. Sorting, paging and the
    Families counted choice change no figure, and stay allowed.
    """
    if not detail(principal) and (refusal is not None or query.narrowed):
        raise role_denied(Capability.FINANCIAL_DETAIL)


def _error(campaign_id, *, status, zone=False):
    """No private filter or exception values, and a way back to the report.

    ``zone`` marks dates sent without the browser's time zone (#558).
    """
    debug_swallowed("report request refused")
    response = HttpResponse(
        render_to_string(
            "stewardship/financial-report-error.html",
            {
                "campaign_id": campaign_id,
                "status": status,
                "zone": zone,
            },
        ),
        status=status,
        headers={"Cache-Control": "no-store"},
    )
    response.stewardship_safe_error = True
    if status == 503:
        response["Retry-After"] = "5"
    # The refusal log's codes for this page of its own (#1403).
    return with_status_code(response)


def _audit(principal, campaign_id, outcome, count=0, total=0):
    """Retain parish-owned access evidence, never a filter, name or amount."""
    # An audit append takes no row locks, so it need not join the
    # writers' work order; waiting there stalled report pages behind
    # every source promotion and installer.
    with transaction.atomic():
        system = SystemConfiguration.objects.select_related(
            "active_configuration__parish"
        ).get()
        record_action(
            Action.FINANCIAL_REPORT_VIEWED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=principal.identity,
            subject_id=campaign_id,
            parish_id=system.active_configuration.parish.pk,
            campaign_id=campaign_id,
            context={"outcome": outcome, "count": count, "matching_count": total},
        )


@only_reads()
@require_http_methods(["GET", "POST"])
def report(request, campaign_id):
    """Hold purge protection through projection, rendering and streaming.

    A GET draws the default view, or the view its own address names (only
    closed choices, ``_parameters``, #1586); identifying filters and
    pagination use native POST.
    Filters refused at a field (``FilterError``) draw the page again,
    answered 400, with the error at that field and the results for no
    filters, as Campaign comparison shows its current day for a refused
    day (#1332); the audit then ends denied, not succeeded.
    """
    finish, handed_off, refusal = None, False, None
    try:
        service = runtime()
        principal = _principal(request, service.store)
        # Admit the campaign before judging the filters, so an unknown campaign
        # is denied rather than described as a filter problem with a dead link.
        admit_report_read(campaign_id)
        # An in-place read of a page drawn with answers that no longer count
        # (#3151) is refused before anything is read or audited; ``content``
        # checks again inside the guard.
        drawn_answers.check(request, counted_now(campaign_id))
        try:
            parameters = _parameters(request)
            size = pop_page_size(parameters, PAGE_SIZES, default=PAGE_SIZE)
            query = FinancialQuery.parse(parameters)
        except FilterError as error:
            # Every closed choice was accepted before a field rule was
            # checked, so the submitted sort is one the selection knows.
            # The Families counted population is a view of the page, not a
            # filter, so it is kept too (#2324).
            refusal, query = (
                error,
                FinancialQuery(sort=error.query.sort, scope=error.query.scope),
            )
        except UnknownZone:
            return _error(campaign_id, status=400, zone=True)
        except ValueError:
            # Only the requester's own filters are a 400. A later ValueError is
            # a data problem that no change of filters could fix.
            return _error(campaign_id, status=400)
        admit_filters(principal, query, refusal)
        _audit(principal, campaign_id, Outcome.STARTED)
        finalized, count, total = False, 0, 0

        def finish(completed):
            """Audit completion once, after releasing the read transaction."""
            nonlocal finalized
            if finalized:
                return
            finalized = True
            outcome = Outcome.SUCCEEDED if completed else Outcome.FAILED
            if completed and refusal is not None:
                # The page was shown, but not for the filters asked for.
                outcome = Outcome.DENIED
            try:
                _audit(
                    principal,
                    campaign_id,
                    outcome,
                    count,
                    total,
                )
            except (DatabaseError, StorageInvariantError) as error:
                emit_failure(error, event=Event.REPORT_AUDIT_FAILED)

        def authorize(guard):
            """Replace the outer actor: a Staff-to-leader change ends this report."""
            nonlocal principal
            fresh = _principal(request, service.store, read_only=True)
            if fresh.identity != principal.identity:
                raise PermissionError("Financial report access changed.")
            principal = fresh
            admit_report_read(campaign_id)

        def content():
            """Only detached authorized data reaches the native report template."""
            nonlocal count, total, query
            # The answers that count now (#3151), chosen once inside the read
            # guard, which waits for go-live.
            scope = counted_now(campaign_id)
            drawn_answers.check(request, scope)
            campaign = Campaign.objects.select_related("active_configuration").get(
                pk=campaign_id
            )
            configuration = campaign.active_configuration.values
            system = SystemConfiguration.objects.select_related(
                "active_configuration__parish"
            ).get()

            def read():
                """One SQL page of ``size`` rows for the current query."""
                return financial_page(
                    campaign_id,
                    query,
                    principal,
                    # SQL honors this only for the snapshot and configuration
                    # it then selects itself, so a concurrent change withholds
                    # money.
                    proof=giving_proof(campaign),
                    parish_name=system.active_configuration.parish.name,
                    configuration=configuration,
                    # The same size drives the table's paging arithmetic.
                    page_size=size,
                    scope=scope,
                )

            result = read()
            # A stale Next click after the result shrank shows the last page.
            moved = clamp_query(query, result["total"], size)
            if moved is not None:
                query = moved
                result = read()
            count, total = len(result["rows"]), result["total"]
            # Each Family name opens its Timeline (#1570) for a viewer who
            # may open it: one read of the page's Family record ids.
            if allows(principal, Capability.CAMPAIGN_REPORT):
                link_families(campaign_id, result["rows"])
            # The export form is offered disabled while the campaign cannot
            # accept new work, so the page never invites a request it refuses.
            mutable = True
            try:
                admit_campaign(campaign_id, mutating=True)
            except PermissionError:
                mutable = False
            context = result | {
                "metadata": with_data_time(result["metadata"]),
                "campaign_id": campaign_id,
                # The current Testing rehearsal's pledges (#3151), and the
                # answers the page is drawn with, which its in-place reads
                # send back (``drawn_answers``).
                "testing": scope.mode == "testing",
                "answers_scope": drawn_answers.token(scope),
                # The Family table, filters and export (#3018).
                "pledges": detail(principal),
                "query": query,
                "query_fields": query.form_values(),
                "frequencies": FREQUENCY_LABELS,
                # The summary's tiles and charts (#720), drawn by chart-v1.js.
                "summary_tiles": summary_tiles(result["summary"], query.narrowed),
                "charts": financial_charts(result["summary"], result["share_choices"]),
                "table": report_table(
                    result["rows"],
                    number=query.page,
                    size=size,
                    total=total,
                    carry=carried_filters(query),
                    sorting=FINANCIAL_SORTING,
                    sort=query.sort,
                    action=reverse("admin:financial_report"),
                    sizes=PAGE_SIZES,
                ),
                "mutable": mutable,
                # The Families counted choice (#2324), in its one place's words.
                "scope_choice_label": SCOPE_CHOICE_LABEL,
                "scope_labels": SCOPE_LABELS,
                # This view's own address, for the address bar (#1586).
                "page_address": page_address(
                    reverse("admin:financial_report"), query, size
                ),
                "request_key": uuid4(),
                # Per request, in the request's language.
                "filter_sizes": line_sizes(FIELD_MESSAGES, FIELD_LINES),
            }
            context["scope_fields"] = scope_fields(query, context["table"])
            if refusal is not None:
                # The filter form shows what was sent, with the error at its
                # field; the panel counts, and the export carries, only the
                # filters the results use (none).
                context |= error_context(refusal, FIELD_IDS, FIELD_LINES) | {
                    "applied": query,
                    "query": refusal.query,
                }
            return iter(
                (
                    render_to_string(
                        "stewardship/financial-report.html", context, request=request
                    ).encode(),
                )
            )

        response = campaign_response(
            request,
            [campaign_id],
            authorize=authorize,
            open_content=content,
            on_close=finish,
        )
        if response.status_code == 503 and not response.streaming:
            # The shared guard has already released its read transaction and
            # answered unavailable inputs itself. Give this report its safe
            # recovery navigation, never private contents.
            return _error(campaign_id, status=503)
        handed_off = response.status_code == 200 and response.streaming
        if handed_off and refusal is not None:
            # The refusal was known before the response was made, so its
            # status is set before any byte is sent.
            refused(response)
        return response
    except drawn_answers.AnswersChanged:
        return drawn_answers.refusal()
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return _error(campaign_id, status=503)
    except ValueError as error:
        # A value the read model could not shape is a persistent defect that
        # every retry reproduces, unlike the transient failures above. Record it
        # for operators before the recovery page, so the page cannot hide it.
        emit_failure(error, event=Event.REPORT_SHAPING_FAILED)
        return _error(campaign_id, status=503)
    finally:
        if finish is not None and not handed_off:
            finish(False)
