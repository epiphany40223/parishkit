"""Complete Ministry captures using the existing fenced export lifecycle."""

from django.db.models import F, Func, IntegerField, Q, TextField
from django.db.models.functions import Coalesce

from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.workflows.models import MinistryRequest


def scope_authorized(principal, scope):
    """Retained operational columns cannot pass through a later role downgrade."""
    return allows(principal, Capability.MINISTRY_REPORT) or (
        scope.get("operational") is False
        and bool(scope.get("ministries"))
        and all(
            allows(principal, Capability.MINISTRY_REPORT, ministry_id=value)
            for value in scope["ministries"]
        )
    )


def offered_ministries(campaign_id):
    """The Ministry DUIDs the campaign offers for an export, as its forms do.

    The campaign's configured Ministries, and a Ministry removed from a live
    campaign that keeps current (not withdrawn) requests, which the report
    offers like any other (#342). A request is kept by its Ministry in
    force: the one an Edit carried it into, else the Family's (#2331), as
    the report SQL reads it. A request for a Member no longer in ParishSoft
    (#1217) does not keep one offered (#1219): the report SQL leaves it
    out, so this asks the same installed standing function, and only for
    the removed Ministries' requests. The command line's ``export
    ministry`` checks its Ministry against it.
    """
    offered = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    configured = set(offered.active_configuration.values.get("ministry_duids", ()))
    kept = (
        MinistryRequest.objects.filter(
            submission__campaign_id=campaign_id, submission__mode="live"
        )
        .exclude(state__in=("cancelled", "superseded"))
        .annotate(
            held=Coalesce(
                "reviewed_ministry_duid", "ministry_duid", output_field=IntegerField()
            )
        )
        .exclude(held__in=configured)
        .annotate(
            standing=Func(
                F("pk"),
                function="stewardship_ministry_request_member_status_v1",
                output_field=TextField(),
            )
        )
        .filter(~Q(entity_kind="member") | Q(standing="current"))
    )
    return configured | set(kept.values_list("held", flat=True))
