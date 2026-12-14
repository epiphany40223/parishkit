"""Native complete-result financial export command with private CSRF POST state."""

from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.views.decorators.http import require_POST

from parishkit.stewardship.accounts.authentication import denial, runtime
from parishkit.stewardship.accounts.policy import Capability
from parishkit.stewardship.accounts.role_refusal import require
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import drawn_answers
from parishkit.stewardship.web.dates import (
    UnknownZone,
    parish_zone,
    refuse_zoneless_dates,
    unasked_zone,
)

from .directories import NoRehearsal
from .export_services import ExportRequestBound
from .export_ui import _redirect
from .export_views import SAFE_FAILURES
from .financial import DATES, FinancialQuery
from .financial_exports import create_financial_export
from .financial_views import _error, _principal
from .privileged_exports import privileged_export
from .read_admission import admit_report_read
from .response_dashboard import counted_now


@require_POST
def create(request, campaign_id):
    """Queue one complete capture of the applied filters; the page is not a pin."""
    try:
        service = runtime()
        # Each Family's pledge: the Family pledges designation (#3018), with
        # its role refusal for anyone without it.
        principal = require(
            _principal(request, service.store), Capability.FINANCIAL_DETAIL
        )
        # An unknown campaign is a denial, never a filter problem with a link
        # back to a page that would only deny again.
        admit_report_read(campaign_id)
        # The answers that count now (#3151). A post from a page drawn with
        # others is refused, and the service checks them again in its lock.
        scope = counted_now(campaign_id)
        drawn_answers.check(request, scope)
        parameters = request.POST.copy()
        parameters.pop("csrfmiddlewaretoken", None)
        # The browser's zone is posted unasked, so it is optional and
        # never refused: a missing or unknown one is the parish's (#1679).
        fields = {"format", "request_key"}
        query_fields = set(FinancialQuery.__dataclass_fields__) - {"page"}
        # A query string is refused first: only the POSTed form's own
        # fields may earn the reload-the-page zone refusal (#558).
        if request.GET:
            raise ValueError("Invalid financial export fields.")
        refuse_zoneless_dates(parameters, fields | query_fields, DATES)
        if set(parameters) - {"browser_timezone"} != fields | query_fields or any(
            len(parameters.getlist(key)) != 1 for key in parameters
        ):
            raise ValueError("Invalid financial export fields.")
        values = {field: parameters.pop(field)[0] for field in fields}
        browser = parameters.pop("browser_timezone", [None])[0]
        # The filters first: a date without its zone earns the reload
        # refusal before the parish's zone is read.
        query = FinancialQuery.parse(parameters)
        zone = unasked_zone(browser, None) or parish_zone()
        # A privileged action (#547): an automation session's post needs
        # --yes and records its fresh-gate event and notice here, rolled back
        # with a refused export (#2780).
        with privileged_export(request, campaign_id):
            result = create_financial_export(
                service.store,
                principal.identity,
                campaign_id=campaign_id,
                query=query,
                format=values["format"],
                browser_timezone=zone,
                request_key=UUID(values["request_key"]),
                scope=scope,
            )
        return _redirect(result.pk)
    except ExportRequestBound:
        return _error(campaign_id, status=409)
    except (drawn_answers.AnswersChanged, NoRehearsal):
        return drawn_answers.refusal(export=True)
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return _error(campaign_id, status=503)
    except UnknownZone:
        return _error(campaign_id, status=400, zone=True)
    except ValueError:
        return _error(campaign_id, status=400)
