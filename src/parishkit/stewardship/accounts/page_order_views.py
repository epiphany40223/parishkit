"""Save the order of the Family form's pages, from Pages and emails (#1063).

The Family pages list posts here. A Review (``preview``) is answered with the
shared review dialog's fragment, the order now and after; its Apply (``confirm``)
with the change's status, which the dialog follows before it redraws the list in
place. The order becomes the campaign's ``family_pages`` value, or no value for
the usual order. The parish's own pages and their highest ID stay as they are.
It can change on an unlocked Testing draft only: this list refuses it from
go-live on, though ``campaigns.admission`` and SQL's campaign pointer guard let
a live campaign change its pages (#1063).
"""

from uuid import uuid4

from django.core import signing
from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.family_pages import (
    KEY,
    own_pages,
    page_order,
    usual_order,
    with_order,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import (
    UserFacingError,
    UserFacingStale,
    stale_page,
    unexpected_fields,
)

from . import admin_navigation
from .admin_editing import (
    confirm_intent,
    error_response,
    form_action,
    principal,
    sign_preview,
)
from .authentication import runtime
from .campaign_views import _scope, _state, _target
from .content_views import _content_campaign, catalog_entries
from .limiting import LimiterUnavailable
from .page_order import order_review, shown_parts
from .policy import Capability, allows
from .request_patch import build_candidate
from .sessions import authenticated_admin

SALT = "stewardship-page-order-preview-v1"
UNCHANGED = _("The pages are already in this order.")


def locked():
    """The refusal of a list drawn before the campaign's structure was locked."""
    return UserFacingStale(
        _("The order of the Family pages can no longer change."),
        fix=_("It locks when the campaign is scheduled or goes live. Reload the page."),
        reason="stale_page",
    )


def posted_order(names, usual):
    """The pages in the order the list posted: each of ``usual`` exactly once."""
    if sorted(names) != sorted(usual):
        raise UserFacingError(
            _("The list of pages isn't complete."),
            fix=_("Nothing was changed. Reload the page and try again."),
        )
    return tuple(names)


def _review(request, service, actor, state, campaign_id, salt):
    """Check a Review and sign it; what its fragment draws."""
    configuration, campaigns, held, fingerprint = state[0], state[1], state[3], state[4]
    campaign = _content_campaign(state, campaign_id)
    if not _target(configuration, campaigns, held, campaign_id)[1]:
        raise locked()
    base = service.store.active()
    digest = configuration.active_configuration.digest
    if base is None or not request.POST.get("base_digest") == base.digest == digest:
        raise stale_page()
    values = campaign.active_configuration.values
    usual = usual_order(values)
    order = posted_order(request.POST.getlist("page"), usual)
    before = page_order(values) or usual
    if order == before:
        # Save waits for a change (data-require-change), so only a request
        # that bypasses the page script meets this.
        raise UserFacingError(UNCHANGED, fix=_("Nothing was changed."))
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(campaign.pk),
            "values": {KEY: with_order(values, order)},
        }
    ]
    build_candidate(base, patch, candidate_id=uuid4())
    pages, _emails = catalog_entries(configuration, campaign)
    shown = shown_parts(values, pages)
    return order_review(before, order, shown, own_pages(values)) | {
        "preview": sign_preview(
            actor=actor,
            configuration=configuration,
            patch=patch,
            salt=salt,
            snapshot=fingerprint,
        )
    }


@require_http_methods(["POST"])
def content_page_order(request, campaign_id):
    """Review or apply a new order of the Family pages (see the module)."""
    try:
        service = runtime()
        actor = principal(request, service)
        filters(request.GET, allowed=set())
        if request.FILES:
            raise unexpected_fields(request.FILES, allowed=())
        action = form_action(
            request.POST,
            preview_fields={"base_digest", "page"},
            multiple_fields={"page"},
        )
        salt = f"{SALT}:{campaign_id}"
        if action == "confirm":
            # Change status leads back to the list, which this address is not.
            listing = reverse("admin:content_catalog")
            receipt = confirm_intent(
                request,
                service,
                actor,
                token=request.POST["preview"],
                salt=salt,
                link=listing,
                current_scope=_scope,
            )
            admin_navigation.remember_origin(request, receipt.request_id, path=listing)
            response = HttpResponseRedirect(
                reverse("admin:configuration_request", args=[receipt.request_id])
            )
        else:
            with work_transaction():
                review = _review(
                    request, service, actor, _state(service), campaign_id, salt
                )
            response = render(
                request, "stewardship/page-order-review.html", {"review": review}
            )
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Content access was revoked.")
        response["Cache-Control"] = "no-store"
        return response
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        LookupError,
        PermissionError,
        StaleRecordError,
        ValueError,
        signing.BadSignature,
    ) as error:
        return error_response(error)
