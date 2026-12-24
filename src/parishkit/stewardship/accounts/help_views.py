"""The help centre and its topic pages (#2614; Stewardship's UI spec, "Help").

``/admin/help/`` shows the topics in their groups' parts (``help.centre``),
with the campaign's phase marked; ``/admin/help/<topic>/`` shows
one topic. Both show a person only what their role reads (``help.access``),
and a topic they may not read is refused as a page of theirs would be, by
role. Help holds no parish data but the campaign's name, so a view of it is
not audited.

A topic's address also answers the Help panel's read of it (#3196; the
shared panel's answer, "Family components" in the ParishKit UI
conventions): a passive GET carrying ``X-ParishKit-Region: help`` gets the
topic alone, which renews no sign-in (UI-S-003), or a 401 once the session
has ended.
"""

from django.db import DatabaseError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext as _
from django.views.decorators.http import require_safe

from parishkit.config import ConfigError
from parishkit.stewardship.help import access, centre, rendering
from parishkit.stewardship.help.topics import load_topics
from parishkit.stewardship.web.refusals import (
    AccessDenied,
    UserFacingMissing,
    UserFacingSignedOut,
    annotate,
)

from .admin_editing import error_response, read_only_read
from .authentication import runtime
from .limiting import LimiterUnavailable
from .policy import role_level
from .role_refusal import role_denied_for, signed_out
from .runtime_models import SystemConfiguration
from .sessions import authenticated_admin, automatic_read

REFUSALS = (
    ConfigError,
    DatabaseError,
    LimiterUnavailable,
    LookupError,
    PermissionError,
)
# The header the Help panel's read carries, and its answer too: the answer
# is the panel's fragment, not a page (help.js shows nothing else).
REGION = "X-ParishKit-Region"


def _reader(request):
    """The signed-in person, whatever their role; refused without a session.

    An automatic read (the Help panel's) renews no sign-in (UI-S-003), nor
    does a read-only session of the operator's command, which may not (#3805).
    """
    actor = authenticated_admin(
        request,
        store=runtime().store,
        activity=not automatic_read(request) and not read_only_read(request),
    )
    if actor is None:
        raise signed_out()
    if role_level(actor.roles) is None:
        raise AccessDenied("Access is unavailable.")
    return actor


def _refusal(topic, actor):
    """Why ``actor`` may not read ``topic``: the role its readers have.

    A topic Ministry leaders read is refused only to one who leads no
    Ministry, which is about scope and not role. A Staff topic refused to a
    Staff member is one of the pages that need the Family pledges
    designation (#3018), such as Pledges, so the refusal names it, as the
    page's own does.
    """
    if "ministry_leader" in topic.roles:
        return AccessDenied("Access is unavailable.")
    if "staff" not in topic.roles:
        return role_denied_for("administrator")
    staff = role_level(actor.roles) == "staff" and not actor.pledges
    return role_denied_for("pledges" if staff else "staff")


def centre_context(actor, campaign):
    """The help centre's template context for ``actor`` and the current campaign.

    Kept apart from the database read so the browser tests render the page
    exactly as the view does.
    """
    phase, shown = centre.phase_of(campaign), centre.centre(actor)
    return {
        "centre": shown,
        # With questions and page topics for one audience only there is
        # nothing to filter.
        "both": len(shown.audience_keys) > 1,
        "headings": centre.HEADINGS,
        "phase": phase,
        "campaign_name": campaign.active_configuration.name if phase else None,
    }


def topic_context(actor, topic):
    """A topic page's template context; its breadcrumb is the topic's title.

    ``linked_from`` is what the page ends with, the topics ``actor`` reads
    that link to it; the Help panel's fragment leaves it out (UI-R-009).
    """
    return {
        "topic": topic,
        "audience": centre.audience_label(topic),
        "body": rendering.topic_html(topic.slug, actor),
        "breadcrumb_label": topic.title,
        "linked_from": centre.linked_from(topic.slug, actor),
    }


@require_safe
def help_centre(request):
    """Show the help centre as the signed-in person's role reads it."""
    try:
        actor = _reader(request)
        # The chrome reuses this read, so the phase and the menu agree.
        configuration = SystemConfiguration.objects.select_related(
            "active_configuration__parish", "current_campaign__active_configuration"
        ).first()
        if configuration is None:
            raise ConfigError("Configuration is unavailable.")
        request._stewardship_display_configuration = configuration
        context = centre_context(actor, configuration.current_campaign)
        response = render(request, "stewardship/help-centre.html", context)
    except REFUSALS as error:
        return error_response(error)
    response["Cache-Control"] = "no-store"
    return response


def panel_context(actor, topic):
    """The Help panel's fragment of a topic: its headings a level lower."""
    return topic_context(actor, topic) | {
        "body": rendering.topic_html(topic.slug, actor, panel=True)
    }


def _panel_answer(request, context):
    """The topic alone, as the Help panel reads it: no page round it.

    Rendered with the request, so the Admin chrome is there for the topic's
    links to grey out as the menu does (``help_links``). Reading the chrome
    renews no sign-in and sets no cookie, so the read stays passive.
    """
    if request is not None:
        # The topic shows no count, so the menu's open-item statement (its
        # costliest part, and run again by every page load while the panel
        # stays open) is skipped: ``_open_counts`` reuses this empty read.
        request._stewardship_open_counts = {}
    html = render_to_string("stewardship/help-panel-topic.html", context, request)
    response = HttpResponse(html, content_type="text/html; charset=utf-8")
    response[REGION] = "help"
    return response


def _panel_refusal(error):
    """The Help panel's refusal: 401 for an ended session, as the panel asks.

    Any other refusal is the page's own, which the panel shows as a topic
    that could not be loaded.
    """
    if not isinstance(error, UserFacingSignedOut):
        return error_response(error)
    # The panel says the session ended in its own words (data-help-state).
    return annotate(JsonResponse({"error": "signed_out"}, status=401), error)


@require_safe
def help_topic(request, topic):
    """Show one topic, or refuse one the signed-in person's role may not read.

    The Help panel's read (``X-ParishKit-Region: help``) gets the topic
    alone (``_panel_answer``), never stored, as the full page is not.
    """
    panel = request.headers.get(REGION) == "help"
    try:
        actor = _reader(request)
        found = load_topics().get(topic)
        if found is None:
            raise UserFacingMissing(
                _("There is no help topic at this address."),
                fix=_("Choose a topic from Help."),
                link=reverse("admin:help"),
                link_label=_("Go to Help"),
            )
        if not access.sees(actor, found):
            raise _refusal(found, actor)
        if panel:
            response = _panel_answer(request, panel_context(actor, found))
        else:
            context = topic_context(actor, found)
            response = render(request, "stewardship/help-topic.html", context)
    except REFUSALS as error:
        response = _panel_refusal(error) if panel else error_response(error)
    response["Cache-Control"] = "no-store"
    patch_vary_headers(response, [REGION])
    return response
