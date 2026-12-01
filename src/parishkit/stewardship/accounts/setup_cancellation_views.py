"""The original login's "Finishing setup" page and its cancellation surface.

It stays usable across setup's YAML selection gap, which is why the access gate
exempts this one path and the view authenticates the original login itself.
"""

from uuid import UUID

from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from parishkit.stewardship.storage import StaleRecordError

from .admin_editing import error_response
from .authentication import runtime
from .policy import Capability, allows
from .sessions import authenticated_admin
from .setup_cancellation import cancel_finalizing_setup, cancellation_status
from .setup_finalization_status import finalization_status
from .setup_finishing import finishing
from .setup_load_again import load_again
from .setup_views import ERRORS, _closed

# The page's live status region, which its poll (?format=status) reads.
STATUS_TEMPLATE = "stewardship/setup-finishing-status.html"
# A POST is Cancel setup ({"attempt"}) unless its action is Load again
# (#2506), whose form also names the failed run and its request key.
LOAD_AGAIN = "load_again"
LOAD_AGAIN_FIELDS = frozenset({"attempt", "action", "task", "request_key"})


def _completed_redirect(request, service, *, polled=None):
    """Completion restores ordinary current-policy checks, never predecessor access.

    A page load goes to the admin home. The finishing page's status poll
    (``polled`` names its format) instead learns that setup is complete, so
    the page can show its Continue link without leaving.
    """
    actor = authenticated_admin(request, store=service.store)
    if not allows(actor, Capability.CONFIGURE):
        raise PermissionError("Setup progress requires an Administrator.")
    if polled == "status":
        response = render(request, STATUS_TEMPLATE, {"overall": "completed"})
    elif polled:
        response = JsonResponse(
            {"overall": "completed", "signature": "completed", "continue": "/admin/"}
        )
    else:
        response = HttpResponseRedirect("/admin/")
    response["Cache-Control"] = "no-store"
    return response


def _progress(request, service, *, polled=None):
    """Render the "Finishing setup" page, or its status for the page's poll.

    ``polled`` is the poll's format: "status" for the page's live status
    region (#1354), "json" for the short machine-readable status. All are
    passive reads: none renews the original login's deadlines. A completion
    racing any read hands off through ordinary authorization.
    """
    try:
        progress = finalization_status(request, service)
        steps = finishing(progress)
        context = progress | steps
        if polled == "json":
            response = JsonResponse(
                {"overall": steps["overall"], "signature": steps["signature"]}
            )
        elif polled:
            response = render(request, STATUS_TEMPLATE, context)
        else:
            response = render(
                request,
                "stewardship/setup-cancel.html",
                context
                | {"status_url": reverse("admin:setup_finishing") + "?format=status"},
            )
        if cancellation_status(request, service) != progress["attempt"]:
            raise StaleRecordError("Setup changed while rendering.")
        return response
    except PermissionError:
        if service.configured():
            return _completed_redirect(request, service, polled=polled)
        raise


@require_http_methods(["GET", "HEAD", "POST"])
def setup_cancellation(request):
    """No draft, credential or contact values are returned across this exception.

    A POST cancels setup, or runs a failed final load again (Load again,
    #2506); both answer with this page again (Post/Redirect/Get), which the
    page's in-place form swaps in.
    """
    try:
        service = runtime()
        posted = request.method == "POST"
        again = posted and request.POST.get("action") == LOAD_AGAIN
        _closed(
            request,
            LOAD_AGAIN_FIELDS if again else {"attempt"},
            query={"format"} if not posted else frozenset(),
        )
        polled = request.GET.get("format") if not posted else None
        if polled is not None and polled not in {"json", "status"}:
            raise ValueError("Invalid progress format.")
        if not posted and service.configured():
            return _completed_redirect(request, service, polled=polled)
        if again:
            load_again(
                request,
                service,
                UUID(request.POST.get("attempt", "")),
                task_id=UUID(request.POST.get("task", "")),
                request_key=UUID(request.POST.get("request_key", "")),
            )
            response = HttpResponseRedirect("/admin/setup/finishing")
        elif posted:
            cancel_finalizing_setup(
                request, service, UUID(request.POST.get("attempt", ""))
            )
            response = HttpResponseRedirect("/admin/setup/finishing")
        else:
            response = _progress(request, service, polled=polled)
        response["Cache-Control"] = "no-store"
        return response
    except ERRORS as error:
        return error_response(error)
