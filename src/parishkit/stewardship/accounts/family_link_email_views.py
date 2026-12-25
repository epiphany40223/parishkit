"""Send to the Testing recipient: one Family's invitation, as a test email.

The Campaign Family directory's rows and a Family's Timeline offer it while
the campaign is a Testing draft (#3235). It is Try this email as real
Families' send (``campaign_family_test``) for one Family and the
invitation's email, reviewed in the shared review dialog: the same signed
review, reasons, allowance, tickets and delivery. Nothing here writes a
ticket or a message of its own, and the Family's own address is never used.
"""

from uuid import UUID

from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import (
    UserFacingStale,
    UserFacingUnavailable,
    unexpected_fields,
)

from .admin_editing import form_action, principal
from .authentication import runtime
from .campaign_family_test import (
    SALT,
    invitation_revision,
    link_email_reasons,
    prepare,
    request_family_link,
)
from .campaign_family_test_views import FamilyTestConfirmForm
from .integration_views import ERRORS, _checked
from .runtime_models import SystemConfiguration
from .setup_views import error_response

# The review answer's reason when ten tests are already on their way. Any
# other reason is ``link_email_reasons``', as the pages show it.
ALLOWANCE_USED = _(
    "Ten Family tests are on their way, the most at once. Try again when one finishes."
)


def _review(request, service, campaign_id):
    """The dialog's review of one Family's email; it sends nothing.

    ``prepare`` refuses anything but the current Testing draft. A reason
    the Family's email can't be sent now, which the page may not know yet,
    is shown with the send unavailable (``data-review-unavailable``) and no
    signed review, so there is nothing to confirm. Both are read under one
    work lock, so they agree.
    """
    revision = invitation_revision(campaign_id)
    if revision is None:
        raise UserFacingUnavailable(
            _("No schedule sends an invitation, so there is no email to send.")
        )
    family = FamilyCampaign.objects.only("family_duid").get(
        pk=UUID(request.POST.get("family", "")), campaign_id=campaign_id
    )
    with work_transaction():
        preview = prepare(
            request, service, campaign_id, revision, (family.family_duid,)
        )
        system = SystemConfiguration.objects.get()
        reasons = link_email_reasons(system, preview.campaign, [family.family_duid])
    reason = None if reasons is None else reasons[family.family_duid]
    if reason is None and not preview.available:
        reason = ALLOWANCE_USED
    return render(
        request,
        "stewardship/family-link-email-review.html",
        {
            "family": preview.families[0],
            "testing_recipient": preview.testing_recipient,
            "unavailable": reason,
            "preview": None
            if reason is not None
            else signing.dumps(preview.binding(), salt=SALT),
        },
    )


def _send(request, service, campaign_id, preview_token):
    """Request the reviewed test, or say in this dialog's words that it is stale.

    A review that expired, or whose facts changed since, is refused with
    what to do next here: choose the button again, which makes a fresh
    review and gives the true reason. The dialog's own words for a 409 say
    to reload, which would lose the directory's filters (they travel only
    in POST bodies).
    """
    try:
        request_family_link(request, service, campaign_id, preview_token=preview_token)
    except StaleRecordError as error:
        raise UserFacingStale(
            _("This review is out of date, so nothing was sent."),
            fix=_("Close this, then choose Send to the Testing recipient again."),
            reason="expired_preview",
        ) from error


@require_POST
def family_link_email(request, campaign_id):
    """Review one Family's email (``preview``), or request it (``confirm``).

    A repeated confirm of one review answers with the ticket already made,
    so nothing is sent twice (``request_tests``).
    """
    try:
        service = runtime()
        filters(request.GET, allowed=set())
        if request.FILES:
            raise unexpected_fields(request.FILES, allowed=())
        action = form_action(request.POST, preview_fields={"family"})
        # The role first, so a refusal never tells whether a Family exists.
        principal(request, service)
        if action == "preview":
            return _checked(request, service, _review(request, service, campaign_id))
        form = FamilyTestConfirmForm(request.POST)
        if not form.is_valid():
            raise ValueError("Confirm the reviewed Family.")
        _send(request, service, campaign_id, form.cleaned_data["preview"])
        # A 200 answer, not a redirect: it redraws nothing, so the filtered
        # list stays as it is, and the marker tells the command line's post
        # that the request was recorded (AUTO-R-018).
        return _checked(
            request,
            service,
            HttpResponse(
                format_html(
                    '<p data-pk-outcome="saved">{}</p>', _("Test email requested.")
                )
            ),
        )
    except ObjectDoesNotExist:
        return error_response(LookupError("Family test configuration is unavailable."))
    except ERRORS as error:
        return error_response(error)
