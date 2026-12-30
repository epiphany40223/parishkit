"""What a locked page and a review say while going live is under way (#4302).

From Start go-live until Production is confirmed, or a stop has finished, the
campaign's gate is closed and most of its settings are locked. A refused change
then says so in one text (``refusal``), with what the page can change once
Production is confirmed. Another hold keeps words of its own (``held``).

The images and the email account aren't locked, but Confirm Production refuses once
they change. Their reviews say so before Apply (``outdates``), in
``components/going-live-notice.html``.

Nothing here locks or unlocks anything: the pages do.
"""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.go_live_sequencing import OPEN_STATES
from parishkit.stewardship.campaigns.production_models import (
    ProductionCleanupCancellation,
    ProductionTransitionRequest,
)
from parishkit.stewardship.web.refusals import UserFacingStale, UserFacingUnavailable

# What each page can change once Production is confirmed. The installer's
# ``campaigns.admission.validate_installation`` and SQL's
# ``stewardship_campaign_pointer_v1`` then lock the campaign's own values, the start
# date and the time zone among them, but no schedule and no report email.
SHARE_OPTIONS = _("Once you confirm Production, only the short labels can change.")
SCHEDULES = _(
    "Once you confirm Production, the schedules and the end date can change again, "
    "but not the start date or the time zone."
)
CONTENT = _(
    "Once you confirm Production, the pages and emails can change again, but not the "
    "“cannot” boxes or your own questions."
)
REPORT_EMAILS = _("Once you confirm Production, report emails can change again.")


def under_way(campaign_id):
    """Whether the campaign's go-live gate is closed, as the SQL admission reads it."""
    return CampaignCredentialState.objects.filter(
        campaign_id=campaign_id, go_live_gate=True
    ).exists()


def refusal(then):
    """A change's refusal while going live, ending with ``then``, the page's own.

    The page isn't out of date, so opening it again would not help.
    """
    return UserFacingUnavailable(
        _("This can't change while going live is under way."),
        # The gate opens only when the deletion has stopped, a while after Stop.
        fix=_(
            "Nothing was saved. To change it, stop go-live on the Go live page "
            "first, and wait until it has stopped. %(then)s"
        )
        % {"then": then},
        title=_("Going live is under way"),
        link=reverse("admin:go_live"),
        link_label=_("Go live"),
        reason="go_live_running",
    )


def held(message):
    """A change's refusal, as ``message`` says, while other campaign work holds it.

    Also for a campaign that isn't the current one.
    """
    return UserFacingStale(
        message,
        fix=_(
            "Nothing was saved. Only the current campaign can change, and not while "
            "other campaign work is running. Try again later."
        ),
        title=_("This can't change right now"),
    )


def started(configuration):
    """The configuration document that going live started with, or None.

    None too once a stop was asked for: a change then harms nothing any more.
    """
    campaign = configuration.current_campaign
    if campaign is None or not under_way(campaign.pk):
        return None
    row = (
        ProductionTransitionRequest.objects.select_related("configuration")
        .filter(campaign_id=campaign.pk)
        .order_by("-created_at", "-id")
        .first()
    )
    if (
        row is None
        or row.state not in OPEN_STATES
        or ProductionCleanupCancellation.objects.filter(request=row).exists()
    ):
        return None
    return row.configuration.canonical_document


def outdates(configuration, document):
    """Whether Confirm Production would refuse ``document``, were it applied now.

    The check is Confirm's own (``confirmation_readiness.sample_settings``): the
    document must still have what Start's test email showed.
    """
    # That module imports the image pages, which ask this.
    from .confirmation_readiness import sample_settings

    begun = started(configuration)
    return begun is not None and sample_settings(document) != sample_settings(begun)


def refuse_held(state, campaign, message, then):
    """Refuse a change of ``campaign`` that ``state`` (``campaign_views._state``)
    doesn't admit: with ``then`` while going live, else with ``message``."""
    if state[3] or state[0].current_campaign_id != campaign.pk:
        raise refusal(then) if under_way(campaign.pk) else held(message)
