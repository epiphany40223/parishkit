"""Native delivery-control previews; GET/HEAD never changes campaign or mail."""

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from parishkit.automation.requests import is_automation_request
from parishkit.config import ConfigError
from parishkit.stewardship.activation_hold import (
    WEB_HOLD_SECONDS,
    refuse_while_changing,
    wait_out_activation,
)
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.web.refusals import (
    SiteBusy,
    annotate,
    unexpected_fields,
    with_codes,
    with_status_code,
)

from . import delivery_control_commands as commands
from .authentication import runtime
from .authority import AuthorityChanging
from .integration_views import ERRORS, _checked
from .limiting import LimiterUnavailable
from .next_mail import held_by_a_pause
from .setup_views import _closed, error_response

# The fixed query of the page that opens after a confirmed pause, resume (#4422)
# or resolution of held messages (#4439), by the command's action, as
# ``STILL_SIGNED_IN`` is Home's. ui-v1.js takes it out of the address, so a reload
# says nothing.
DONE = {"pause": "mail=paused", "resume": "mail=resumed", "resolve": "mail=resolved"}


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
        marked = request.META.get("QUERY_STRING") in DONE.values()
        _closed(request, fields, request.GET if marked else ())
        if action == "confirm":
            with refuse_while_changing():
                command = commands.confirm(
                    request, service, campaign_id, token=request.POST.get("preview", "")
                )
            return _checked(
                request, service, HttpResponseRedirect(_landing(request, command))
            )
        if request.method == "POST":
            with refuse_while_changing():
                context = _previewed(request, service, campaign_id, action)
        else:
            context = commands.page(request, service, campaign_id)
            context["done"] = _done(request, context["campaign"])
        if "preview" in context:
            context["preview"] = commands.shown_preview(campaign_id, context["preview"])
        return _checked(
            request,
            service,
            render(request, "stewardship/delivery-control.html", context),
        )
    except commands.SenderCheckRequired:
        return _sender_check_required(request, service, campaign_id)
    except SiteBusy as error:
        return _refused(request, service, campaign_id, error, site_busy=error.refusal)
    except commands.ResumeRefused as error:
        return _refused(
            request, service, campaign_id, error, resume_refused=error.blocks
        )
    except commands.PreviewOutdated as error:
        return _refused(request, service, campaign_id, error, code="stale_version")
    except ObjectDoesNotExist:
        return error_response(LookupError("Delivery controls are unavailable."))
    except ERRORS as error:
        return error_response(error)


def _landing(request, command):
    """Where a confirmation leads: this page, which says once what was done (#4422).

    pk-admin's outcome says it already, so its page has no such line.
    """
    address = reverse("admin:delivery_control")
    return (
        address
        if is_automation_request(request)
        else f"{address}?{DONE[command.action]}"
    )


def _done(request, campaign):
    """The confirmed action the page's address names, while it is still so.

    None on any other address, and once mail was resumed or paused again
    meanwhile. Held messages are resolved only after the close, and may leave
    mail paused: the line says whether they did. It goes by the address and how
    mail stands alone, so that address typed by hand on a closed campaign draws
    the line though nothing was resolved.
    """
    query = request.META.get("QUERY_STRING")
    if query == DONE["resolve"]:
        return "resolve" if campaign.state == "closed" else None
    now = "pause" if campaign.delivery_paused else "resume"
    return now if query == DONE[now] else None


def _previewed(request, service, campaign_id, action):
    """The page's context with the preview a post asked for; it changes nothing."""
    context = commands.page(request, service, campaign_id)
    typed = _typed(request)
    if action in {"preview_pause", "preview_resume"}:
        preview = (
            commands.preview_pause
            if action == "preview_pause"
            else commands.preview_resume
        )
        context["preview"], context["control_token"] = preview(
            request, service, campaign_id, reason=typed["reason"]
        )
        if action == "preview_pause":
            # Only shown, so not part of the signed preview (#4479).
            context["holds_up"] = held_by_a_pause(context["campaign"], _now())
    elif action == "preview_resolve":
        if any(request.POST[kind] != "yes" for kind in typed["types"]):
            raise ValueError("Invalid held-message selection.")
        context["preview"], context["control_token"] = commands.preview_resolution(
            request, service, campaign_id, **typed
        )
    else:
        # No sources: an unknown action value, not an unexpected field.
        raise unexpected_fields()
    return context


def _typed(request):
    """What a preview's form posted: its reason, decision and ticked types."""
    return {
        "reason": request.POST.get("reason", ""),
        "decision": request.POST.get("decision", ""),
        "types": sorted(
            kind for kind in commands.RESOLVABLE_TYPES if kind in request.POST
        ),
    }


def _refused(request, service, campaign_id, error, *, code="not_available", **refusal):
    """Draw the page again when a post met another change being applied (#4099),
    a resume or a release met something that has to be done first (#4111, #4122),
    the confirmed preview no longer holds (#4296), or no preview can be made now
    (#4372), whose words come from the page as it is drawn. ``code`` is the
    refusal's closed code.

    Nothing was done. The page says so (``refusal`` is the context of its words)
    and its form, if it is still offered, keeps what was typed (the ticked types
    only while their decision is offered too), but not the
    preview: the change being applied may be one that a preview does not
    outlive. No page can be drawn while the settings file is ahead of the
    database, so the drawing (never the action) is tried again for at most
    ``WEB_HOLD_SECONDS``; then, or when the page can't be read, the plain error
    page says that this post did nothing.
    """

    def drawn():
        """The page for an Administrator still signed in, read afresh."""
        context = commands.page(request, service, campaign_id)
        action, typed = request.POST.get("action", ""), _typed(request)
        if action == "confirm":
            action, typed = commands.previewed(
                request, service, request.POST.get("preview", "")
            )
        # By its action: another Administrator may have paused mail just now,
        # and a reason for pausing is none for resuming.
        action = str(action).removeprefix("preview_")
        if action == "resolve" and not context["resolution"].get(typed["decision"]):
            # The list then falls to another decision, such as a cancellation, which
            # must not take over the ticks made for this one.
            typed = typed | {"types": []}
        context["typed"] = {action: typed}
        context.update(refusal)
        if isinstance(error, commands.PreviewOutdated):
            context["outdated"] = commands.outdated_words(
                context, action, error.numbers, previewing=error.previewing
            )
        response = render(
            request, "stewardship/delivery-control.html", context, status=409
        )
        return _checked(request, service, response)

    try:
        response = wait_out_activation(drawn, limit=WEB_HOLD_SECONDS, durable=False)
    except (AuthorityChanging, ConfigError, DatabaseError, LimiterUnavailable):
        # The post's own transaction rolled back before this reading, so it surely
        # did nothing. Its words say no more: how mail stands was not read (#4296).
        return error_response(error)
    except ObjectDoesNotExist:
        return error_response(LookupError("Delivery controls are unavailable."))
    except ERRORS as refused:
        return error_response(refused)
    return annotate(with_codes(response, code), error)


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
