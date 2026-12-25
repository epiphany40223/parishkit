"""The Administrator-only Finish the campaign page (#527).

``finish_campaign`` finds what is left; this module admits the reader, reads
and renders. The page is a GET that changes nothing and has no action. It is
read when it is opened and again when its tab is shown again (ui-v1.js,
``data-reread-on-show``), which renews no sign-in; it never polls, because
the memberships to renew are read from whole rosters. It records no audit
event of its own: it shows counts, and each page that it links records its
own view.
"""

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.shortcuts import render
from django.views.decorators.http import require_safe

from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.jobs.delivery_views import UNAVAILABLE
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.refusals import mark_not_input, unavailable_response
from parishkit.stewardship.web.report_errors import report_unavailable

from . import admin_context, admin_navigation, review_work
from .authentication import denial, runtime
from .finish_campaign import read_facts, read_renewals
from .policy import Capability
from .role_refusal import SHARED_REFUSALS, require
from .role_refusal import response as role_response
from .runtime_models import SystemConfiguration
from .sessions import authenticated_admin, automatic_read, database_now

TEMPLATE = "stewardship/finish-campaign.html"
PAGE = "finish_campaign"


def _principal(request, store, *, read_only=False):
    """Only an Administrator, freshly checked; an automatic re-read is passive."""
    actor = authenticated_admin(
        request,
        store=store,
        activity=not read_only and not automatic_read(request),
        read_only=read_only,
    )
    return require(actor, Capability.CONFIGURE)


def _observe(store):
    """One read-only snapshot: ``(configuration, campaign, state, facts, now)``.

    None while a restore is under review. ``state`` is the menu state; the
    facts are read only once the campaign has closed.
    """
    from parishkit.stewardship.campaigns.models import Campaign

    from .configuration_installation import coherent_configuration

    with read_transaction():
        configuration = coherent_configuration(store)
        if configuration.restore_review_required:
            return None
        campaign = None
        if configuration.current_campaign_id is not None:
            campaign = Campaign.objects.select_related("active_configuration").get(
                pk=configuration.current_campaign_id
            )
            # The chrome reads the current campaign too; give it this row.
            configuration.current_campaign = campaign
        now = database_now()
        state = admin_context.menu_state(campaign, configuration)
        facts = None
        if admin_navigation.MENU_REASONS[PAGE](state) is None:
            facts = read_facts(configuration, campaign, now)
        return configuration, campaign, state, facts, now


@require_safe
def finish_campaign(request):
    """What is left before the site can be taken down; reads and links only."""
    try:
        filters(request.GET, allowed=set())
        service = runtime()
        actor = _principal(request, service.store)
        found = _observe(service.store)
        if found is None:
            return report_unavailable()
        configuration, campaign, state, facts, now = found
        reason = admin_navigation.MENU_REASONS[PAGE](state)
        if reason is not None:
            # The access gate answers a browser first; this answers a
            # command session, which that gate leaves to the view.
            greyed = admin_navigation.Greyed(
                admin_navigation.PAGES[PAGE].label, reason, None
            )
            return mark_not_input(unavailable_response(greyed.refusal()))
        # Its own guard, so outside the snapshot; not read for a campaign
        # without Ministries, whose page is greyed out.
        listed = admin_navigation.MENU_REASONS["memberships_to_renew"](state) is None
        facts["renewals"] = read_renewals(campaign.pk) if listed else None
        # The chrome reuses this snapshot, and reads the review counts in its
        # own statement, as for Home's Review work (review_work.with_counts).
        flags = review_work.read_flags(actor)
        request._stewardship_display_now = now
        request._stewardship_display_configuration = configuration
        request._stewardship_review_flags = flags
        response = render(
            request,
            TEMPLATE,
            {"facts": facts, "review": {"flags": flags, "campaign": campaign}},
        )
        # Withheld from a reader signed out or demoted, or once a restore
        # begins, while the page was read.
        with transaction.atomic():
            if _principal(request, service.store, read_only=True) != actor:
                return denial()
            if SystemConfiguration.objects.filter(
                restore_review_required=True
            ).exists():
                return report_unavailable()
        response["Cache-Control"] = "no-store"
        return response
    except SHARED_REFUSALS as error:
        return role_response(error)
    except PermissionError:
        return denial()
    except (DatabaseError, *UNAVAILABLE, ObjectDoesNotExist):
        return report_unavailable()
    except ValueError:
        return validation_response([FieldError(ErrorCode.INVALID)], status=400)
