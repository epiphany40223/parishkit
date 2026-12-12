"""Public campaign status without credential lookup or household information."""

from dataclasses import dataclass

from django.utils.translation import gettext as _

from parishkit.stewardship.accounts.configuration_installation import (
    coherent_configuration,
)
from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.lifecycle import portal_admitted
from parishkit.stewardship.campaigns.runtime import _now, campaign_facts
from parishkit.stewardship.web.presentation import parish_date

from .page_content import public_substitutions, render_pages


@dataclass(frozen=True)
class UnavailablePage:
    """Fallback text and optional sanitized, campaign-wide parish instructions.

    ``ended`` marks the after-close page, which rejected links and codes also
    show (#1793); it is decided from campaign state alone, never a credential.
    ``opens`` marks the before-start page, which names the opening date and
    has its own heading (#3089).
    """

    message: str
    content: str = ""
    ended: bool = False
    opens: bool = False


def unavailable_page(service):
    """Return only campaign-wide display text; route admission remains independent.

    Exact UTC interval checks use the same domain clock as sign-in and Submit.
    Dates in the message are parish civil dates, not midnight converted into a
    different browser date. Setup/restore maintenance remains the outer gate.
    """
    configuration = coherent_configuration(service.store)
    campaign = configuration.current_campaign
    if campaign is None:
        return UnavailablePage("There is no campaign open for responses at this time.")
    definition = campaign.active_configuration
    now = _now()
    # The campaign by the name Families know it by (#3089); the start is the
    # parish's civil date, so no time zone is named.
    name = definition.name or "The campaign"
    if (
        campaign.state in {"closed", "archived", "purging", "purged"}
        or now >= definition.ends_at
    ):
        return _page(
            configuration, definition, "post_end", f"{name} has ended.", ended=True
        )
    # A Testing draft opens before its start too (#3143), so only Production
    # shows the before-start page.
    if configuration.mode != "testing" and now < definition.starts_at:
        return _page(
            configuration,
            definition,
            "pre_start",
            f"{name} opens on {parish_date(definition.start_date)}.",
            opens=True,
        )
    if not portal_admitted(campaign_facts(campaign, configuration), now):
        return UnavailablePage("The campaign is not open for responses at this time.")
    scope = CampaignCredentialState.objects.filter(campaign=campaign).first()
    if scope is None or scope.go_live_gate or scope.population_dirty:
        return UnavailablePage(
            "The campaign is being prepared. Please try again later."
        )
    if configuration.mode == "testing" and (
        scope.rehearsal_epoch_id is None or scope.rehearsal_epoch.state != "active"
    ):
        return UnavailablePage(
            "The Testing campaign is being prepared. Please try again later."
        )
    return None


def _page(configuration, definition, slot, fallback, **flags):
    """Keep date admission text even when an optional parish block is empty.

    ``flags`` are the page's ``ended`` or ``opens`` mark.
    """
    blocks = render_pages(
        definition.configuration_id,
        definition,
        {slot},
        public_substitutions(configuration.active_configuration.parish, definition),
    )
    return UnavailablePage(fallback, blocks.get(slot, ""), **flags)


def public_help(service, slot):
    """Render campaign-wide sign-in/denial instructions without credential lookup."""
    if slot not in {"login_help", "access_denied"}:
        raise ValueError("Unsupported public help slot.")
    configuration = coherent_configuration(service.store)
    if configuration.current_campaign is None:
        return ""
    definition = configuration.current_campaign.active_configuration
    return _page(configuration, definition, slot, "").content


def family_portal_title(service):
    """Title the Family form with the campaign's configured name.

    Admins set that name in Campaign settings (e.g. "Stewardship 2027"), so
    Families see something meaningful instead of a generic heading. Without a
    current campaign the parish name is used, then a neutral fallback.
    """
    configuration = coherent_configuration(service.store)
    campaign = configuration.current_campaign
    name = campaign.active_configuration.name if campaign is not None else ""
    if name:
        return name
    parish = getattr(configuration.active_configuration, "parish", None)
    return parish.name if parish is not None and parish.name else _("Stewardship")


def family_login_title(service):
    """Title the Family sign-in page "<campaign name> sign-in".

    Admins set the campaign name in Campaign settings, so the sign-in page
    matches the form's own title (``family_portal_title``). A campaign without
    a name falls back to what it collects: Ministry and financial answers make
    it a stewardship renewal, household and Member details a census. Without a
    current campaign the neutral "Family sign-in" is used. Family pages say
    "sign-in", never "login" (#3089).
    """
    configuration = coherent_configuration(service.store)
    campaign = configuration.current_campaign
    if campaign is None:
        return _("Family sign-in")
    name = campaign.active_configuration.name
    if name:
        return _("%(name)s sign-in") % {"name": name}
    modules = set(campaign.active_configuration.values["modules"])
    stewardship = bool(modules & {"ministry", "financial"})
    census = "census" in modules
    if stewardship and census:
        return _("Family stewardship and census sign-in")
    if census:
        return _("Family census sign-in")
    if stewardship:
        return _("Family stewardship sign-in")
    return _("Family sign-in")
