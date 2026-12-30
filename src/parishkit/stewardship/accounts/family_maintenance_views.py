"""The Admin page that closes and reopens the Family portal (see family_maintenance).

Reading the page needs a current Administrator. Changing the switch is a POST
with a CSRF token, a privileged action like others, and is recorded in the
audit log. Through an automation session the change is a fresh-gated action
(admin-automation spec, "Fresh-gated actions"): its ``post`` needs ``--yes``
and records the fresh-gate event and notice, as the retired ``portal
maintenance set`` command did (#2780).
"""

from django.core import signing
from django.db import DatabaseError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from parishkit.automation.requests import is_automation_request
from parishkit.config import ConfigError
from parishkit.stewardship.web.refusals import with_default_code

from . import family_maintenance
from .actor_names import actor_names
from .admin_editing import error_response, principal
from .authentication import runtime
from .limiting import LimiterUnavailable
from .runtime_models import SystemConfiguration
from .sessions import sign_in_instant
from .setup_views import _closed


def _page(request, *, message="", error=None):
    """Render the switch, with the reader's message and its error at the field.

    A refused message comes back in its field with the server's reason
    beside it (400), not on an error page.
    """
    state = family_maintenance.current_state(cached=False)
    campaign = SystemConfiguration.objects.values_list("current_campaign_id").first()
    campaign_id = (campaign or (None,))[0]
    response = render(
        request,
        "stewardship/family-portal-maintenance.html",
        {
            "state": state,
            # By name, linked to the user's Timeline (#2259).
            "closed_by": actor_names([state.actor_id]).get(str(state.actor_id)),
            "message_limit": family_maintenance.MESSAGE_LIMIT,
            # Either mode: Testing email can be paused too (#531).
            "delivery_url": reverse("admin:delivery_control") if campaign_id else None,
            "message": message,
            "message_error": error,
        },
        status=400 if error else 200,
    )
    response["Cache-Control"] = "no-store"
    if error:
        # The refusal page is this page, safe to show as it is (not the
        # generic "Invalid request." the middleware draws for other 400s).
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return response


@require_http_methods(["GET", "HEAD", "POST"])
def family_portal(request):
    """Show whether Families can use the portal, and let an Administrator switch it."""
    try:
        service = runtime()
        if request.method == "POST":
            _closed(request, {"action", "message"})
            action = request.POST.get("action")
            if action not in {"close", "open"}:
                raise ValueError("Unknown maintenance action.")
            actor = principal(request, service)
            message = request.POST.get("message", "")
            if action == "close":
                try:
                    family_maintenance.clean_message(message)
                except ValueError as error:
                    return _page(request, message=message, error=str(error))
            try:
                with transaction.atomic():
                    # A privileged action: an automation session's post needs
                    # --yes, and its fresh-gate event and notice are recorded
                    # here, rolled back with a refused change (AlreadySet). A
                    # person's post records nothing more.
                    sign_in_instant(request)
                    family_maintenance.set_closed(
                        actor,
                        closed=action == "close",
                        message=message,
                    )
            except family_maintenance.AlreadySet:
                # A second click, or another Administrator was first: the page
                # shows the state asked for (#4420). Refused when a message
                # would be lost without a word; pk-admin is always told.
                kept = family_maintenance.current_state(cached=False).message
                sent = family_maintenance.clean_message(message)
                lost = action == "close" and sent not in ("", kept)
                if lost or is_automation_request(request):
                    raise
            response = HttpResponseRedirect(reverse("admin:family_portal"))
            response["Cache-Control"] = "no-store"
            return response
        _closed(request, set())
        principal(request, service)
        return _page(request)
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        LookupError,
        PermissionError,
        ValueError,
        signing.BadSignature,
    ) as error:
        return error_response(error)
