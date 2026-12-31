"""Tell whoever types into ParishSoft that its new data isn't taken in (#4463).

A full refresh in which some counts fell too far is refused, and so is every
later one until the change is accepted (``source.drop_acceptance``). Until then
nothing typed into ParishSoft becomes Confirmed or Renewed, so the lists that
wait for a refresh look as if it had never been typed. Administrators have the
critical-problems banner and System health; Staff have neither. So Memberships to
renew and the worklists whose entries a refresh confirms (Census changes,
Ministry requests, Pledges) say it above their filters
(``components/refused-refresh.html``). A Ministry leader types nothing into
ParishSoft and never sees Entered by hand, so a leader's page says nothing.

The notice goes by itself once data is in: ``live-status-v1.js`` polls
``refused_refresh_status``, a passive status that is never audited. A worklist's
rows follow by themselves (``web.review_live``); Memberships to renew has no such
rows, so its status asks for one re-read of the page (``reread``).
"""

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import F, Subquery
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_safe

from parishkit.stewardship.accounts.authentication import denial, runtime
from parishkit.stewardship.accounts.policy import Capability
from parishkit.stewardship.accounts.role_refusal import require
from parishkit.stewardship.accounts.sessions import authenticated_admin
from parishkit.stewardship.source.drop_models import SourceDropCount
from parishkit.stewardship.source.snapshot_models import SourceCurrent, SourceSnapshot
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web.security import private_response

from .export_views import SAFE_FAILURES
from .read_admission import admit_report_read

TEMPLATE = "stewardship/components/refused-refresh.html"


def refused_data_time():
    """When the data in use was read, while newer data is refused, else None.

    Refused as System health's ParishSoft refresh tile shows it
    (``system_health._refused``): a full refresh was refused for its counts and
    none was promoted since. One that failed for another reason, or is running,
    neither starts nor ends it. One statement, which reads the newest row of two
    small tables (a row in the first is a count some refusal recorded).
    """
    refused = SourceDropCount.objects.order_by("-created_at").values("created_at")
    taken = (
        SourceSnapshot.objects.filter(kind="full", state="promoted")
        .order_by("-promoted_at")
        .values("promoted_at")
    )
    return (
        SourceCurrent.objects.annotate(
            refused_at=Subquery(refused[:1]), taken_at=Subquery(taken[:1])
        )
        .filter(refused_at__gt=F("taken_at"))
        .values_list("snapshot__started_at", flat=True)
        .first()
    )


def notice_region(since, reread):
    """What the component draws: the notice while ``since``, else its end."""
    query = "?reread=1" if reread else ""
    return {
        "since": since,
        "reread": reread,
        "url": reverse("admin:refused_refresh_status") + query,
    }


def refused_refresh_context(*, reread=False):
    """The page context of the notice; empty while no data is refused.

    ``reread`` is for a page whose rows don't follow a refresh by themselves:
    it re-reads itself once when data is in.
    """
    since = refused_data_time()
    return {} if since is None else {"refused_refresh": notice_region(since, reread)}


@require_safe
def status(request, campaign_id):
    """The notice's passive status: the notice, or that data is in again.

    For whoever sees the notice, Staff and Administrators. Never audited, and
    never extends the sign-in.
    """
    try:
        service = runtime()
        principal = authenticated_admin(request, store=service.store, activity=False)
        require(principal, Capability.CAMPAIGN_REPORT)
        if request.GET.dict() not in ({}, {"reread": "1"}):
            raise ValueError("Invalid refused refresh status options.")
        admit_report_read(campaign_id)
        region = notice_region(refused_data_time(), "reread" in request.GET)
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        # The page's own line says that it tries again.
        return private_response("Status unavailable.\n", status=503)
    except ValueError:
        return private_response("Invalid status options.\n", status=400)
    html = render_to_string(TEMPLATE, {"refused_refresh": region})
    return HttpResponse(html, headers={"Cache-Control": "no-store"})
