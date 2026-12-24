"""Native delivery-control previews; GET/HEAD never changes campaign or mail."""

from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import unexpected_fields, with_status_code

from . import delivery_control_commands as commands
from .authentication import runtime
from .installation_lock import ConfigurationBusy
from .integration_views import ERRORS, _checked
from .setup_views import _closed, error_response


@require_http_methods(["GET", "HEAD", "POST"])
def control(request, campaign_id):
    """Require closed input, CSRF and current authority for every explicit intent."""
    try:
        service = runtime()
        action = request.POST.get("action") if request.method == "POST" else None
        fields = {"action", "reason"}
        if action == "confirm":
            fields = {"action", "preview"}
        elif action == "preview_resolve":
            fields |= {"decision", *commands.RESOLVABLE_TYPES}
        _closed(
            request,
            fields,
        )
        if action == "confirm":
            commands.confirm(
                request, service, campaign_id, token=request.POST.get("preview", "")
            )
            return _checked(
                request,
                service,
                HttpResponseRedirect(reverse("admin:delivery_control")),
            )
        context = commands.page(request, service, campaign_id)
        if action in {"preview_pause", "preview_resume"}:
            preview = (
                commands.preview_pause
                if action == "preview_pause"
                else commands.preview_resume
            )
            context["preview"], context["control_token"] = preview(
                request, service, campaign_id, reason=request.POST.get("reason", "")
            )
        elif action == "preview_resolve":
            types = sorted(
                kind for kind in commands.RESOLVABLE_TYPES if kind in request.POST
            )
            if any(request.POST[kind] != "yes" for kind in types):
                raise ValueError("Invalid held-message selection.")
            context["preview"], context["control_token"] = commands.preview_resolution(
                request,
                service,
                campaign_id,
                reason=request.POST.get("reason", ""),
                decision=request.POST.get("decision", ""),
                types=types,
            )
        elif request.method == "POST":
            # No sources: an unknown action value, not an unexpected field.
            raise unexpected_fields()
        if "preview" in context:
            context["preview"] = commands.shown_preview(campaign_id, context["preview"])
        return _checked(
            request,
            service,
            render(request, "stewardship/delivery-control.html", context),
        )
    except commands.SenderCheckRequired:
        return _sender_check_required(request, service, campaign_id)
    except ConfigurationBusy:
        return error_response(
            StaleRecordError("Another operation is finishing; retry delivery control.")
        )
    except ObjectDoesNotExist:
        return error_response(LookupError("Delivery controls are unavailable."))
    except ERRORS as error:
        return error_response(error)


def _sender_check_required(request, service, campaign_id):
    """Draw the page again when a needed sender check is missing (#1288).

    The refused preview or confirmation changed nothing. The page, read
    afresh, shows Resume (or Release) unavailable with the reason and the
    link to the test send in place, so the Administrator is never sent to
    the generic "This information changed" page for this refusal.
    """
    context = commands.page(request, service, campaign_id)
    context["sender_check_refused"] = True
    return _checked(
        request,
        service,
        # The refusal log's codes for this page's own refusal (#1444).
        with_status_code(
            render(request, "stewardship/delivery-control.html", context, status=409),
            "sender_check_required",
        ),
    )
