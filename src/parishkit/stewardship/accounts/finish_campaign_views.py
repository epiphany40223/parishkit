"""The Administrator-only Finish the campaign page and its download (#527).

``finish_campaign`` finds what is left; this module admits the reader, reads
and renders. The page is a GET that changes nothing. Its one form downloads
next year's starting file (``campaign_setup_file``), which changes nothing
either but is recorded. The page is
read when it is opened and again when its tab is shown again (ui-v1.js,
``data-reread-on-show``), which renews no sign-in; it never polls, because
the memberships to renew are read from whole rosters. It records no audit
event of its own: it shows counts, and each page that it links records its
own view.
"""

from zoneinfo import ZoneInfo

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST, require_safe

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.jobs.delivery_views import UNAVAILABLE
from parishkit.stewardship.version import VERSION
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.exports import download_headers, page_download
from parishkit.stewardship.web.refusals import (
    UserFacingUnavailable,
    mark_not_input,
    unavailable_response,
)
from parishkit.stewardship.web.report_errors import report_unavailable

from . import (
    admin_context,
    admin_navigation,
    campaign_setup_file,
    review_work,
)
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


def _observe(store, read=read_facts):
    """One read-only snapshot: ``(configuration, campaign, state, facts, now)``.

    None while a restore is under review. ``state`` is the menu state; the
    facts, ``read(configuration, campaign, now)``, are read only once the
    campaign has closed.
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
            facts = read(configuration, campaign, now)
        return configuration, campaign, state, facts, now


def _too_early(state):
    """The menu's refusal while the page is greyed out, else None.

    The access gate answers a browser's page load first; this answers a
    command session and the download, which that gate leaves to the view.
    """
    reason = admin_navigation.MENU_REASONS[PAGE](state)
    if reason is None:
        return None
    greyed = admin_navigation.failed_close_link(
        admin_navigation.Greyed(admin_navigation.PAGES[PAGE].label, reason, None),
        state,
    )
    return mark_not_input(unavailable_response(greyed.refusal()))


def _still_admitted(request, store, actor):
    """The refusal of a reader signed out or demoted, or once a restore begins,
    while the answer was read; else None. Inside the caller's transaction."""
    if _principal(request, store, read_only=True) != actor:
        return denial()
    if SystemConfiguration.objects.filter(restore_review_required=True).exists():
        return report_unavailable()
    return None


@require_safe
def finish_campaign(request):
    """What is left before the site can be taken down."""
    try:
        filters(request.GET, allowed=set())
        service = runtime()
        actor = _principal(request, service.store)
        found = _observe(service.store)
        if found is None:
            return report_unavailable()
        configuration, campaign, state, facts, now = found
        if (refusal := _too_early(state)) is not None:
            return refusal
        # Its own guard, so outside the snapshot; not read for a campaign
        # without Ministries, whose page is greyed out.
        listed = admin_navigation.MENU_REASONS["memberships_to_renew"](state) is None
        facts["renewals"] = read_renewals(campaign, now) if listed else None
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
        with transaction.atomic():
            if (refusal := _still_admitted(request, service.store, actor)) is not None:
                return refusal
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


# Said when another download of the file is still being made.
BUSY = UserFacingUnavailable(
    _("Another download of this file is being made."),
    title=_("The file isn't ready yet"),
    fix=_("Try again in a moment."),
)


@page_download("campaign_setup_file")
@require_POST
def campaign_setup_file_download(request):
    """Answer with next year's starting file, made from the setup as it is now.

    Admitted as the page is. The setup is read in one snapshot and the
    pictures' bytes after it: what a text or the look uses can't be deleted. A
    picture that can't be read is left out by name, and counted for the row. One
    file is made at a time (``campaign_setup_file.alone``). Access is checked
    again once it is made, in the transaction that records the download: by its
    counts, size and digest, never a text or a name.
    """
    try:
        filters(request.GET, allowed=set())
        service = runtime()
        actor = _principal(request, service.store)
        found = _observe(
            service.store,
            lambda configuration, campaign, now: campaign_setup_file.current_setup(
                configuration, campaign
            ),
        )
        if found is None:
            return report_unavailable()
        _configuration, campaign, state, setup, now = found
        if (refusal := _too_early(state)) is not None:
            return refusal
        with transaction.atomic():
            if not campaign_setup_file.alone():
                return mark_not_input(unavailable_response(BUSY))
            body, setup = campaign_setup_file.write(
                setup,
                campaign_setup_file.read_picture,
                release=VERSION,
                made_on=now.astimezone(
                    ZoneInfo(campaign.active_configuration.timezone)
                ).date(),
            )
            if (refusal := _still_admitted(request, service.store, actor)) is not None:
                return refusal
            record_action(
                Action.CAMPAIGN_SETUP_FILE_DOWNLOADED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=actor.identity,
                subject_id=campaign.pk,
                context={
                    "outcome": Outcome.SUCCEEDED,
                    "count": setup.missing,
                    "matching_count": len(setup.pictures),
                    "file_size": len(body),
                    "file_fingerprint": setup.fingerprint,
                },
            )
        return HttpResponse(
            body,
            headers=download_headers(setup.file_name, content_type="application/json"),
        )
    except SHARED_REFUSALS as error:
        return role_response(error)
    except PermissionError:
        return denial()
    except (DatabaseError, *UNAVAILABLE, ObjectDoesNotExist):
        return report_unavailable()
    except ValueError:
        return validation_response([FieldError(ErrorCode.INVALID)], status=400)
